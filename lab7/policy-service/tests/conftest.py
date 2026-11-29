import pytest
from fastapi.testclient import TestClient

from app.main import create_app


class FakeEurekaClient:
    """Zamiennik klienta Eureka: bez rejestru i bez sieci."""

    def __init__(self):
        self.starts = 0
        self.stops = 0
        self.calls = []

    async def start(self):
        self.starts += 1

    async def stop(self):
        self.stops += 1

    async def do_service(self, service_name, path, return_type=None, timeout=None):
        self.calls.append((service_name, path))
        raise AssertionError("Policy Service does not call other services")


@pytest.fixture
def eureka_fake():
    return FakeEurekaClient()


@pytest.fixture
def client(eureka_fake):
    with TestClient(create_app(eureka_client=eureka_fake)) as test_client:
        yield test_client


def policy_body(policy_id=10, **overrides):
    body = {
        "id": policy_id,
        "provider": "ZGON – Zintegrowana Gwarancja Ochrony Niefortunnej",
        "name": "Testowa",
        "conditions": "Uszkodzenia podczas jazdy.",
        "rate_percent": 6.5,
        "deposits": {"S": 500, "A": 400, "B": 300, "C": 200},
        "covered_categories": ["B", "A"],
        "max_coverage_pln": 3000,
    }
    body.update(overrides)
    return body
