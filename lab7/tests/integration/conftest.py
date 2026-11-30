"""Fixture klientów HTTP dla testów integracyjnych LAB7 (funkcje pomocnicze: helpers.py).

`client` wysyła klucz obsługi (X-Staff-Key), bo testy przygotowują dane także akcjami obsługi
(nowe hulajnogi, przeglądy). `customer` to klient wypożyczalni - bez klucza.
"""
import httpx
import pytest

from helpers import GATEWAY_URL, STAFF_HEADERS


@pytest.fixture
def client():
    with httpx.Client(base_url=GATEWAY_URL, timeout=15.0, trust_env=False, headers=STAFF_HEADERS) as http:
        yield http


@pytest.fixture
def customer():
    with httpx.Client(base_url=GATEWAY_URL, timeout=15.0, trust_env=False) as http:
        yield http
