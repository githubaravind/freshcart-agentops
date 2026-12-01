"""FreshCart -- a small online grocery store used as the target for the AI fixer agent."""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import catalog, inventory, pricing
from .db import Base, SessionLocal, engine, get_session
from .models import Order, OrderItem, Product
from .schemas import (
    BreakdownOut,
    CheckoutRequest,
    OrderOut,
    ProductOut,
    QuoteRequest,
)
from .telemetry import (
    cart_value_inr,
    checkout_failures,
    current_trace_id,
    http_duration,
    http_requests,
    instrument_app,
    log,
    low_stock_events,
    orders_placed,
    revenue_inr,
    setup_telemetry,
    tracer,
)

setup_telemetry()

STATIC_DIR = Path(__file__).parent / "static"


def seed_catalog() -> None:
    with SessionLocal() as db:
        if db.scalar(select(func.count(Product.id))):
            return
        db.add_all(Product(**row) for row in catalog.SEED_PRODUCTS)
        db.commit()
        log.info("Seeded %d products", len(catalog.SEED_PRODUCTS))


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)
    seed_catalog()
    yield


app = FastAPI(title="FreshCart", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def record_http_metrics(request: Request, call_next):
    """RED metrics for /api routes, and a JSON 500 that carries the trace id."""
    if not request.url.path.startswith("/api"):
        return await call_next(request)

    start = time.perf_counter()
    try:
        response = await call_next(request)
        status = response.status_code
    except Exception as exc:  # noqa: BLE001 - we log, record and return a 500
        span = trace.get_current_span()
        span.record_exception(exc)
        span.set_status(Status(StatusCode.ERROR, str(exc)))
        log.exception("Unhandled error on %s %s", request.method, request.url.path)
        status = 500
        response = JSONResponse(
            status_code=500,
            content={"detail": "Something went wrong on our side.", "trace_id": current_trace_id()},
        )

    route = request.scope.get("route")
    attrs = {
        "http.route": getattr(route, "path", "unmatched"),
        "http.request.method": request.method,
        "http.response.status_code": str(status),
    }
    http_requests.add(1, attrs)
    http_duration.record((time.perf_counter() - start) * 1000, attrs)
    return response


# ---------------------------------------------------------------- helpers

def _line_items(db: Session, req: QuoteRequest) -> tuple[list[pricing.LineItem], dict[str, Product]]:
    skus = [item.sku for item in req.items]
    products = {p.sku: p for p in db.scalars(select(Product).where(Product.sku.in_(skus)))}
    missing = [sku for sku in skus if sku not in products]
    if missing:
        checkout_failures.add(1, {"reason": "unknown_product"})
        raise HTTPException(status_code=404, detail=f"Unknown product(s): {', '.join(missing)}")
    items = [
        pricing.LineItem(
            sku=i.sku,
            name=products[i.sku].name,
            unit_price=products[i.sku].price_paise,
            quantity=i.quantity,
        )
        for i in req.items
    ]
    return items, products


def _price(items: list[pricing.LineItem], code: str | None) -> pricing.PriceBreakdown:
    with tracer.start_as_current_span("cart.price") as span:
        span.set_attribute("cart.line_count", len(items))
        span.set_attribute("cart.discount_code", code or "")
        try:
            breakdown = pricing.price_cart(items, code)
        except pricing.PricingError as exc:
            checkout_failures.add(1, {"reason": "invalid_discount"})
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        span.set_attribute("cart.total_paise", breakdown.total)
        cart_value_inr.record(breakdown.total / 100)
        return breakdown


# ---------------------------------------------------------------- routes

@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/api/categories", response_model=list[str])
def list_categories(db: Session = Depends(get_session)):
    return list(db.scalars(select(Product.category).distinct().order_by(Product.category)))


@app.get("/api/products", response_model=list[ProductOut])
def list_products(q: str | None = None, category: str | None = None,
                  db: Session = Depends(get_session)):
    products = db.scalars(select(Product).order_by(Product.category, Product.name))
    return catalog.search_products(products, query=q, category=category)


@app.post("/api/cart/quote", response_model=BreakdownOut)
def quote(req: QuoteRequest, db: Session = Depends(get_session)):
    items, _ = _line_items(db, req)
    return BreakdownOut(**_price(items, req.discount_code).__dict__)


@app.post("/api/checkout", response_model=OrderOut, status_code=201)
def checkout(req: CheckoutRequest, db: Session = Depends(get_session)):
    items, products = _line_items(db, req)

    with tracer.start_as_current_span("checkout.check_stock"):
        problems = inventory.check_availability({s: p.stock for s, p in products.items()}, items)
        if problems:
            checkout_failures.add(1, {"reason": "out_of_stock"})
            log.warning("Checkout rejected, insufficient stock: %s", "; ".join(problems))
            raise HTTPException(status_code=409, detail=problems)

    breakdown = _price(items, req.discount_code)

    with tracer.start_as_current_span("checkout.reserve_stock"):
        for item in items:
            product = products[item.sku]
            product.stock -= item.quantity
            if inventory.stock_level(product.stock, product.max_stock) == "low":
                low_stock_events.add(1, {"sku": product.sku})
                log.warning("Low stock: %s has %d left", product.sku, product.stock)

    with tracer.start_as_current_span("checkout.save_order"):
        order = Order(
            customer_name=req.customer_name.strip(),
            discount_code=breakdown.discount_code,
            subtotal=breakdown.subtotal,
            discount=breakdown.discount,
            delivery_fee=breakdown.delivery_fee,
            gst=breakdown.gst,
            total=breakdown.total,
            items=[
                OrderItem(sku=i.sku, name=i.name, unit_price=i.unit_price, quantity=i.quantity)
                for i in items
            ],
        )
        db.add(order)
        db.commit()
        db.refresh(order)

    orders_placed.add(1, {"status": "placed", "discount_code": breakdown.discount_code or "none"})
    revenue_inr.add(breakdown.total / 100)
    log.info("Order %d placed: %d lines, total Rs %.2f", order.id, len(items), breakdown.total / 100)
    return order


@app.get("/api/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int, db: Session = Depends(get_session)):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@app.post("/api/admin/restock")
def restock(db: Session = Depends(get_session)):
    """Reset every product to its seed stock level (used by the load generator and demos)."""
    seed_stock = {row["sku"]: row["stock"] for row in catalog.SEED_PRODUCTS}
    products = list(db.scalars(select(Product)))
    for product in products:
        product.stock = seed_stock.get(product.sku, product.stock)
    db.commit()
    log.info("Restocked %d products", len(products))
    return {"restocked": len(products)}


# ---------------------------------------------------------------- UI

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


instrument_app(app, engine)
