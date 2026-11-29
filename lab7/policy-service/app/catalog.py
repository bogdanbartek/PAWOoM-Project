"""Katalog startowy: polisy fikcyjnego zewnętrznego ubezpieczyciela.

W prawdziwym wdrożeniu dane pochodziłyby z API ubezpieczyciela. Tu usługa sama
je udostępnia, a pozostałe usługi traktują ją jak system zewnętrzny.
"""
from app.models import Deposits, Policy

PROVIDER = "ZGON – Zintegrowana Gwarancja Ochrony Niefortunnej"


def initial_policies() -> dict[int, Policy]:
    policies = [
        Policy(
            id=1,
            provider=PROVIDER,
            name="Podstawowa",
            conditions=(
                "Uszkodzenia hulajnogi powstałe podczas jazdy. Udział własny do wysokości kaucji. "
                "Nie obejmuje kradzieży ani szkód wyrządzonych osobom trzecim."
            ),
            rate_percent=5.0,
            deposits=Deposits(S=400.0, A=300.0, B=200.0, C=150.0),
            covered_categories=["A", "B", "C"],
            max_coverage_pln=2000.0,
        ),
        Policy(
            id=2,
            provider=PROVIDER,
            name="Komfort",
            conditions=(
                "Uszkodzenia hulajnogi i kradzież zgłoszona policji w ciągu 24 h. "
                "Obniżony udział własny. Nie obejmuje szkód wyrządzonych osobom trzecim."
            ),
            rate_percent=8.0,
            deposits=Deposits(S=300.0, A=200.0, B=150.0, C=100.0),
            covered_categories=["S", "A", "B", "C"],
            max_coverage_pln=5000.0,
        ),
        Policy(
            id=3,
            provider=PROVIDER,
            name="Premium",
            conditions=(
                "Pełne pokrycie uszkodzeń i kradzieży oraz OC wobec osób trzecich. "
                "Najniższa kaucja. Dostępna tylko dla hulajnóg kategorii S i A."
            ),
            rate_percent=12.0,
            deposits=Deposits(S=150.0, A=100.0, B=80.0, C=50.0),
            covered_categories=["S", "A"],
            max_coverage_pln=10000.0,
        ),
    ]
    return {policy.id: policy for policy in policies}
