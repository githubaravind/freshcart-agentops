# Presenter notes: the planted bugs

> Spoilers. These are the bugs deliberately left in the store so the AI fixer
> agent has real work to do in the demo. In Step 3 the agent is sandboxed to the
> `store/` folder, so it cannot read this file and "cheat".

Each bug below has a ready-to-paste GitHub issue written the way a customer or
on-call engineer would report it -- symptom only, no hint at the fix.

| # | Symptom | Where it shows up in Grafana | Root cause (don't paste this) |
|---|---------|------------------------------|-------------------------------|
| 1 | Checkout with Alphonso mangoes returns HTTP 500 | **5xx error rate** stat goes red; **Failed traces** table fills with `/api/checkout` traces; **Store error logs** shows `ZeroDivisionError` | `inventory.stock_level` divides by `max_stock`, which is `0` for seasonal items |
| 2 | `SAVE10` gives ₹10 off instead of 10 % | **Orders per minute by discount code** keeps working -- this is a *silent* business bug, found by a customer, not by alerts | `pricing.discount_for` treats `percent` as rupees (`value * 100`) |
| 3 | An order of exactly ₹500 is charged ₹40 delivery | Not visible in technical metrics | `pricing.delivery_fee` uses `>` instead of `>=` |
| 4 | Searching `milk` finds nothing, `Milk` works | Spikes of empty search results (try it in the UI) | `catalog.search_products` is case-sensitive |
| 5 | A negative quantity produces a negative bill and *adds* stock | Not visible in metrics -- a security-style bug | `schemas.CartItemIn.quantity` has no `ge=1` / upper bound |

Good demo order: **#1** (observability catches it -> agent fixes it -> error
rate drops), then **#2** (agent fixes a pure-logic bug and writes the missing
test), then **#5** if you want to talk about input validation.

---

## Issue texts to paste (Step 2)

### 1. Checkout crashes when the cart has Alphonso mangoes
Customers report "Checkout failed -- our team has been alerted" whenever the
cart contains **Alphonso Mangoes**. Other carts check out fine. Grafana shows
`/api/checkout` 500s; the error toast includes a trace ID.

Steps: add Alphonso Mangoes to the cart -> enter a name -> Place order.
Expected: order is placed. Actual: HTTP 500.

### 2. SAVE10 discount gives only ₹10 off
The homepage promises "SAVE10 for 10% off". On a ₹1,000 cart the discount line
shows −₹10 instead of −₹100. FRESH20 looks wrong in the same way.

### 3. ₹500 order still charged delivery
"Free delivery on orders of ₹500 or more" -- but a cart that comes to exactly
₹500 after discounts is still charged ₹40 delivery.

### 4. Product search is case-sensitive
Searching `milk` returns no products; `Milk` returns Toned Milk. Same for
`tomatoes` vs `Tomatoes`. Search should ignore case.

### 5. Negative quantities are accepted by the API
`POST /api/cart/quote` and `/api/checkout` accept `"quantity": -3`, producing a
negative bill and increasing stock. Quantities must be between 1 and 20.

```bash
curl -X POST http://localhost:8000/api/cart/quote -H "Content-Type: application/json" \
  -d '{"items":[{"sku":"VEG-TOM-1","quantity":-3}]}'
```
