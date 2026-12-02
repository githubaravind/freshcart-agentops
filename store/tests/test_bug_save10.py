import pytest
from app.pricing import LineItem, price_cart

def test_save10_percentage_discount():
    # Rs 1,000 cart subtotal (100000 paise), SAVE10 should give 10% = 10000 paise (Rs 100)
    from app.pricing import LineItem, price_cart
    items = [LineItem(sku="A", name="A", unit_price=100000, quantity=1)]
    b = price_cart(items, "SAVE10")
    assert b.discount == 10000

def test_fresh20_percentage_discount():
    # Rs 10,000 cart subtotal (1000000 paise), FRESH20 should give 20% = 200000 paise, capped at 15000 paise (Rs 150)
    from app.pricing import LineItem, price_cart
    items = [LineItem(sku="B", name="B", unit_price=1000000, quantity=1)]
    b = price_cart(items, "FRESH20")
    assert b.discount == 15000
