import pytest

from fastapi.testclient import TestClient
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_checkout_alphonso_mangoes(client):
    r = client.post(
        "/api/checkout",
        json={"customer_name": "Test User", "items": [{"sku": "FRU-MNG-1", "quantity": 1}]},
    )
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["items"][0]["sku"] == "FRU-MNG-1"
