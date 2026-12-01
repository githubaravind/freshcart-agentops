"""Product catalogue: seed data and search."""
from __future__ import annotations

from typing import Iterable, Protocol

# price_paise: price per unit in paise. max_stock: restock target (0 = seasonal, no target).
SEED_PRODUCTS: list[dict] = [
    {"sku": "FRU-BAN-1", "name": "Robusta Bananas", "category": "Fruits", "unit": "1 dozen", "price_paise": 6_000, "stock": 120, "max_stock": 150, "emoji": "🍌"},
    {"sku": "FRU-APL-1", "name": "Shimla Apples", "category": "Fruits", "unit": "1 kg", "price_paise": 18_000, "stock": 60, "max_stock": 80, "emoji": "🍎"},
    {"sku": "FRU-MNG-1", "name": "Alphonso Mangoes", "category": "Fruits", "unit": "1 dozen", "price_paise": 59_900, "stock": 40, "max_stock": 0, "emoji": "🥭"},
    {"sku": "FRU-GRP-1", "name": "Green Grapes", "category": "Fruits", "unit": "500 g", "price_paise": 9_000, "stock": 35, "max_stock": 50, "emoji": "🍇"},
    {"sku": "VEG-TOM-1", "name": "Tomatoes", "category": "Vegetables", "unit": "1 kg", "price_paise": 4_000, "stock": 200, "max_stock": 250, "emoji": "🍅"},
    {"sku": "VEG-ONI-1", "name": "Onions", "category": "Vegetables", "unit": "1 kg", "price_paise": 3_500, "stock": 300, "max_stock": 300, "emoji": "🧅"},
    {"sku": "VEG-POT-1", "name": "Potatoes", "category": "Vegetables", "unit": "1 kg", "price_paise": 3_000, "stock": 250, "max_stock": 300, "emoji": "🥔"},
    {"sku": "VEG-SPN-1", "name": "Palak (Spinach)", "category": "Vegetables", "unit": "250 g", "price_paise": 2_500, "stock": 18, "max_stock": 100, "emoji": "🥬"},
    {"sku": "DAI-MLK-1", "name": "Toned Milk", "category": "Dairy", "unit": "1 L", "price_paise": 5_400, "stock": 150, "max_stock": 200, "emoji": "🥛"},
    {"sku": "DAI-PNR-1", "name": "Fresh Paneer", "category": "Dairy", "unit": "200 g", "price_paise": 9_000, "stock": 45, "max_stock": 60, "emoji": "🧀"},
    {"sku": "DAI-CRD-1", "name": "Curd", "category": "Dairy", "unit": "400 g", "price_paise": 4_500, "stock": 80, "max_stock": 100, "emoji": "🥣"},
    {"sku": "BAK-BRD-1", "name": "Whole Wheat Bread", "category": "Bakery", "unit": "400 g", "price_paise": 5_000, "stock": 70, "max_stock": 90, "emoji": "🍞"},
    {"sku": "BAK-PAV-1", "name": "Ladi Pav", "category": "Bakery", "unit": "6 pcs", "price_paise": 3_000, "stock": 40, "max_stock": 60, "emoji": "🥖"},
    {"sku": "STA-RCE-1", "name": "Sona Masoori Rice", "category": "Staples", "unit": "5 kg", "price_paise": 42_000, "stock": 50, "max_stock": 60, "emoji": "🍚"},
    {"sku": "STA-ATT-1", "name": "Chakki Atta", "category": "Staples", "unit": "5 kg", "price_paise": 28_500, "stock": 55, "max_stock": 60, "emoji": "🌾"},
    {"sku": "STA-DAL-1", "name": "Toor Dal", "category": "Staples", "unit": "1 kg", "price_paise": 16_500, "stock": 90, "max_stock": 120, "emoji": "🫘"},
    {"sku": "SNK-CHP-1", "name": "Masala Banana Chips", "category": "Snacks", "unit": "200 g", "price_paise": 8_000, "stock": 65, "max_stock": 80, "emoji": "🍟"},
    {"sku": "SNK-TEA-1", "name": "Assam Tea", "category": "Snacks", "unit": "250 g", "price_paise": 14_000, "stock": 75, "max_stock": 100, "emoji": "🍵"},
]


class HasCatalogFields(Protocol):
    name: str
    category: str


def search_products(products: Iterable[HasCatalogFields], query: str | None = None,
                    category: str | None = None) -> list:
    """Filter products by free-text query (name or category) and exact category."""
    results = list(products)
    if category:
        results = [p for p in results if p.category == category]
    if query:
        q = query.strip()
        results = [p for p in results if q in p.name or q in p.category]
    return results
