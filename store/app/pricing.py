"""Cart pricing rules for FreshCart.

All money values are integers in paise (1 INR = 100 paise) so that we never
lose a rupee to floating-point rounding.
"""
from __future__ import annotations

from dataclasses import dataclass

GST_RATE_PERCENT = 5
DELIVERY_FEE_PAISE = 4_000  # Rs 40
FREE_DELIVERY_THRESHOLD_PAISE = 50_000  # Rs 500 -> orders of Rs 500 or more ship free

# type: "percent" -> value is a percentage of the subtotal
#       "flat"    -> value is an amount in paise
DISCOUNT_CODES: dict[str, dict] = {
    "SAVE10": {"type": "percent", "value": 10, "min_subtotal": 0},
    "FLAT50": {"type": "flat", "value": 5_000, "min_subtotal": 30_000},
    "FRESH20": {"type": "percent", "value": 20, "min_subtotal": 100_000, "max_discount": 15_000},
}


class PricingError(ValueError):
    """Raised when a cart cannot be priced (bad discount code, etc.)."""


@dataclass(frozen=True)
class LineItem:
    sku: str
    name: str
    unit_price: int  # paise
    quantity: int


@dataclass(frozen=True)
class PriceBreakdown:
    subtotal: int
    discount: int
    delivery_fee: int
    gst: int
    total: int
    discount_code: str | None = None


def subtotal(items: list[LineItem]) -> int:
    return sum(item.unit_price * item.quantity for item in items)


def discount_for(code: str | None, cart_subtotal: int) -> int:
    """Return the discount in paise for a code, or raise PricingError."""
    if not code:
        return 0
    rule = DISCOUNT_CODES.get(code.strip().upper())
    if rule is None:
        raise PricingError(f"Unknown discount code: {code}")
    if cart_subtotal < rule["min_subtotal"]:
        raise PricingError(
            f"{code.upper()} needs a minimum order of Rs {rule['min_subtotal'] // 100}"
        )

    if rule["type"] == "percent":
        amount = (cart_subtotal * rule["value"]) // 100
    else:
        amount = rule["value"]

    if "max_discount" in rule:
        amount = min(amount, rule["max_discount"])
    return min(amount, cart_subtotal)


def delivery_fee(amount_after_discount: int) -> int:
    if amount_after_discount >= FREE_DELIVERY_THRESHOLD_PAISE:
        return 0
    return DELIVERY_FEE_PAISE


def gst(taxable_amount: int) -> int:
    """GST rounded half-up to the nearest paisa."""
    return (taxable_amount * GST_RATE_PERCENT + 50) // 100


def price_cart(items: list[LineItem], discount_code: str | None = None) -> PriceBreakdown:
    sub = subtotal(items)
    disc = discount_for(discount_code, sub)
    taxable = sub - disc
    fee = delivery_fee(taxable)
    tax = gst(taxable)
    return PriceBreakdown(
        subtotal=sub,
        discount=disc,
        delivery_fee=fee,
        gst=tax,
        total=taxable + tax + fee,
        discount_code=discount_code.strip().upper() if discount_code else None,
    )
