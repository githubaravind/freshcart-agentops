"""Simulated shoppers so the dashboards have something to show.

Standard library only. Behaviour mix (per action):
  browse / search / quote / checkout, with occasional discount codes and the
  odd seasonal-mango order -- which is how the planted bugs surface in Grafana.
"""
from __future__ import annotations

import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request

STORE = os.getenv("STORE_URL", "http://localhost:8000").rstrip("/")
RPS = float(os.getenv("REQUESTS_PER_SECOND", "2"))
MANGO_PROBABILITY = float(os.getenv("MANGO_PROBABILITY", "0.2"))  # share of carts with mangoes (triggers the demo bug)
NAMES = ["Asha", "Ravi", "Meera", "Arjun", "Fatima", "Karthik", "Priya", "Sanjay", "Divya", "Imran"]
SEARCHES = ["milk", "Milk", "atta", "Tomatoes", "dal", "bread", "Mangoes", "tea"]
CODES = [None] * 6 + ["SAVE10", "SAVE10", "FLAT50", "FRESH20", "WELCOME"]


def call(method: str, path: str, body: dict | None = None) -> tuple[int, object]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(STORE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return res.status, json.loads(res.read() or b"null")
    except urllib.error.HTTPError as err:
        return err.code, None
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return 0, None


def random_cart(products: list[dict]) -> list[dict]:
    pool = [p for p in products if p["stock"] > 3]
    picks = random.sample(pool, k=min(len(pool), random.randint(1, 4)))
    if random.random() < MANGO_PROBABILITY:  # someone wants seasonal mangoes
        mango = next((p for p in products if p["sku"] == "FRU-MNG-1" and p["stock"] > 0), None)
        if mango and mango not in picks:
            picks.append(mango)
    return [{"sku": p["sku"], "quantity": random.randint(1, 3)} for p in picks]


def main() -> None:
    print(f"loadgen -> {STORE} at ~{RPS} actions/s", flush=True)
    products: list[dict] = []
    stats: dict[int, int] = {}
    last_report = last_restock = time.time()
    while True:
        started = time.time()
        if started - last_restock > 300:  # the warehouse truck arrives every 5 minutes
            call("POST", "/api/admin/restock")
            products, last_restock = [], started
        if not products or random.random() < 0.1:
            status, body = call("GET", "/api/products")
            products = body if status == 200 and body else products
        if not products:
            time.sleep(2)
            continue

        roll = random.random()
        if roll < 0.30:
            status, _ = call("GET", "/api/products?q=" + urllib.parse.quote(random.choice(SEARCHES)))
        elif roll < 0.55:
            status, _ = call("POST", "/api/cart/quote",
                             {"items": random_cart(products), "discount_code": random.choice(CODES)})
        else:
            status, _ = call("POST", "/api/checkout", {
                "customer_name": random.choice(NAMES),
                "items": random_cart(products),
                "discount_code": random.choice(CODES),
            })
        stats[status] = stats.get(status, 0) + 1

        if time.time() - last_report > 30:
            print("responses by status:", dict(sorted(stats.items())), flush=True)
            last_report = time.time()
        time.sleep(max(0.0, 1 / RPS - (time.time() - started)))


if __name__ == "__main__":
    main()
