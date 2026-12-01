import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:  # runs lifespan -> creates tables + seeds catalogue
        yield c


def test_healthz(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_lists_products_and_categories(client):
    products = client.get("/api/products").json()
    assert len(products) >= 10
    assert "Dairy" in client.get("/api/categories").json()


def test_quote(client):
    r = client.post("/api/cart/quote", json={"items": [{"sku": "VEG-TOM-1", "quantity": 2}]})
    assert r.status_code == 200
    body = r.json()
    assert body["subtotal"] == 8_000
    assert body["total"] == body["subtotal"] - body["discount"] + body["gst"] + body["delivery_fee"]


def test_checkout_places_order_and_reduces_stock(client):
    before = {p["sku"]: p["stock"] for p in client.get("/api/products").json()}
    r = client.post(
        "/api/checkout",
        json={"customer_name": "Asha", "items": [{"sku": "DAI-MLK-1", "quantity": 2}]},
    )
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["items"][0]["quantity"] == 2
    after = {p["sku"]: p["stock"] for p in client.get("/api/products").json()}
    assert after["DAI-MLK-1"] == before["DAI-MLK-1"] - 2
    assert client.get(f"/api/orders/{order['id']}").status_code == 200


def test_unknown_product_is_404(client):
    r = client.post("/api/cart/quote", json={"items": [{"sku": "NOPE", "quantity": 1}]})
    assert r.status_code == 404


def test_insufficient_stock_is_409(client):
    r = client.post(
        "/api/checkout",
        json={"customer_name": "Ravi", "items": [{"sku": "VEG-SPN-1", "quantity": 999}]},
    )
    assert r.status_code == 409
