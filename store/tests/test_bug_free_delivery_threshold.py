import pytest

from app.pricing import DELIVERY_FEE_PAISE, LineItem, price_cart


def item(price_rupees: int, qty: int = 1, sku: str = "X") -> LineItem:
    return LineItem(sku=sku, name=sku, unit_price=price_rupees * 100, quantity=qty)


def test_exactly_500_free_delivery():
    # Subtotal exactly Rs 500, no discount, should have free delivery
    b = price_cart([item(500)])
    assert b.subtotal == 50_000
    assert b.delivery_fee == 0
