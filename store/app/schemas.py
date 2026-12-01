from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class CartItemIn(BaseModel):
    sku: str
    quantity: int


class QuoteRequest(BaseModel):
    items: list[CartItemIn] = Field(min_length=1)
    discount_code: str | None = None


class CheckoutRequest(QuoteRequest):
    customer_name: str = Field(min_length=1, max_length=80)


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    category: str
    unit: str
    price_paise: int
    stock: int
    emoji: str


class BreakdownOut(BaseModel):
    subtotal: int
    discount: int
    delivery_fee: int
    gst: int
    total: int
    discount_code: str | None = None


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    unit_price: int
    quantity: int


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    customer_name: str
    created_at: datetime
    discount_code: str | None
    subtotal: int
    discount: int
    delivery_fee: int
    gst: int
    total: int
    items: list[OrderItemOut]
