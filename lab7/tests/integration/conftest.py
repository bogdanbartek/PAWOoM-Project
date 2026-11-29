"""Fixture klienta HTTP dla testów integracyjnych LAB7 (funkcje pomocnicze: helpers.py)."""
import httpx
import pytest

from helpers import GATEWAY_URL


@pytest.fixture
def client():
    with httpx.Client(base_url=GATEWAY_URL, timeout=15.0, trust_env=False) as http:
        yield http
