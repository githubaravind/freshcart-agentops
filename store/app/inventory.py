"""Stock checks for FreshCart."""
from __future__ import annotations

from .pricing import LineItem

LOW_STOCK_PERCENT = 20


def check_availability(stock_by_sku: dict[str, int], items: list[LineItem]) -> list[str]:
    """Return a human-readable problem for every line the store cannot fulfil."""
    problems: list[str] = []
    for item in items:
        available = stock_by_sku.get(item.sku, 0)
        if available < item.quantity:
            problems.append(f"Only {available} x {item.name} left (you asked for {item.quantity})")
    return problems


def stock_level(stock: int, max_stock: int) -> str:
    """Classify remaining stock against the product's restock target.

    max_stock is the quantity the warehouse restocks up to.
    """
    if stock <= 0 or not max_stock:
        return "out_of_stock" if stock <= 0 else "in_stock"
    percent_left = stock * 100 / max_stock
    return "low" if percent_left < LOW_STOCK_PERCENT else "in_stock"
