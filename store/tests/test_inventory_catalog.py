from dataclasses import dataclass

from app.catalog import search_products
from app.inventory import check_availability, stock_level
from app.pricing import LineItem


def test_check_availability_flags_shortages():
    items = [
        LineItem(sku="A", name="Apples", unit_price=100, quantity=5),
        LineItem(sku="B", name="Bread", unit_price=100, quantity=1),
    ]
    problems = check_availability({"A": 2, "B": 10}, items)
    assert problems == ["Only 2 x Apples left (you asked for 5)"]


def test_stock_levels():
    assert stock_level(0, 100) == "out_of_stock"
    assert stock_level(10, 100) == "low"
    assert stock_level(50, 100) == "in_stock"


@dataclass
class P:
    name: str
    category: str


PRODUCTS = [P("Toned Milk", "Dairy"), P("Curd", "Dairy"), P("Tomatoes", "Vegetables")]


def test_search_by_name():
    assert [p.name for p in search_products(PRODUCTS, "Milk")] == ["Toned Milk"]


def test_filter_by_category():
    assert [p.name for p in search_products(PRODUCTS, category="Dairy")] == ["Toned Milk", "Curd"]
