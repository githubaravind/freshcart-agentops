import pytest

from app.pricing import (
    DELIVERY_FEE_PAISE,
    LineItem,
    PricingError,
    gst,
    price_cart,
    subtotal,
)


def item(price_rupees: int, qty: int = 1, sku: str = "X") -> LineItem:
    return LineItem(sku=sku, name=sku, unit_price=price_rupees * 100, quantity=qty)


def test_subtotal_multiplies_quantity():
    assert subtotal([item(40, 3), item(54, 2)]) == (120 + 108) * 100


def test_small_order_pays_delivery_and_gst():
    b = price_cart([item(100, 2)])  # Rs 200
    assert b.subtotal == 20_000
    assert b.discount == 0
    assert b.delivery_fee == DELIVERY_FEE_PAISE
    assert b.gst == 1_000  # 5% of Rs 200
    assert b.total == 20_000 + 1_000 + DELIVERY_FEE_PAISE


def test_large_order_ships_free():
    b = price_cart([item(400, 2)])  # Rs 800
    assert b.delivery_fee == 0


def test_flat_discount_applies_above_minimum():
    b = price_cart([item(350)], "flat50")  # Rs 350 >= Rs 300 minimum
    assert b.discount == 5_000
    assert b.discount_code == "FLAT50"


def test_flat_discount_below_minimum_is_rejected():
    with pytest.raises(PricingError):
        price_cart([item(100)], "FLAT50")


def test_unknown_code_is_rejected():
    with pytest.raises(PricingError):
        price_cart([item(100)], "FREEFOOD")


def test_gst_rounds_half_up():
    assert gst(10) == 1  # 0.5 paise rounds up
    assert gst(9) == 0
