"""Modele Pydantic (kontrakt API) usługi płatności.

LAB7: klient podaje liczbę dni wypożyczenia, a kwotę liczy usługa
(dni × stawka dzienna kategorii hulajnogi, patrz pricing.py).

LAB7 (sens biznesowy): płatność obejmuje całą kwotę dla klienta - wypożyczenie, składkę
i kaucję (dopisywane przez INSURANCE-SERVICE). Po przeglądzie hulajnogi zdarzenie
DepositSettled zamyka płatność: zapisuje zwrot kaucji, potrącenia i ewentualną dopłatę.

Statusy:  pending --pay--> paid --DepositSettled--> closed
          pending --cancel--> cancelled      pending --pay po czasie rezerwacji--> expired
"""
from typing import Literal

from pydantic import BaseModel, Field

from app.pricing import MAX_RENTAL_DAYS, MIN_RENTAL_DAYS

PaymentStatus = Literal["pending", "paid", "closed", "cancelled", "expired"]


class PaymentCreate(BaseModel):
    id: int = Field(gt=0)
    # Tylko odniesienie do hulajnogi - jej dane należą do Scooter Rental Service.
    scooter_id: int = Field(gt=0)
    rental_days: int = Field(ge=MIN_RENTAL_DAYS, le=MAX_RENTAL_DAYS)


class InsuranceCharges(BaseModel):
    """Składka i kaucja dopisywane do płatności przez INSURANCE-SERVICE."""

    insurance_id: int = Field(gt=0)
    premium: float = Field(ge=0, le=1_000_000)
    deposit: float = Field(ge=0, le=1_000_000)


class Payment(BaseModel):
    id: int
    scooter_id: int
    # Kopia kategorii i stawki z chwili utworzenia płatności: późniejsza zmiana cennika
    # nie zmienia kwoty już wystawionej płatności.
    category: str
    rental_days: int
    daily_rate: float
    # Kwota za samo wypożyczenie (dni × stawka).
    amount: float
    status: PaymentStatus = "pending"
    # Hulajnoga jest zarezerwowana dla tej płatności do tej chwili (ISO 8601, UTC).
    reserved_until: str | None = None
    # Ubezpieczenie z kaucją (wymagane do zapłaty).
    insurance_id: int | None = None
    premium: float = 0.0
    deposit: float = 0.0
    # Do zapłaty: wypożyczenie + składka + kaucja.
    total_amount: float
    paid_at: str | None = None
    # Rozliczenie kaucji po przeglądzie (z DepositSettled).
    deposit_deducted: float | None = None
    deposit_refund: float | None = None
    amount_due: float | None = None
    settled_at: str | None = None


class PaymentDetails(BaseModel):
    payment: Payment
    # Aktualne dane hulajnogi pobrane z SCOOTER-SERVICE w chwili żądania (nie kopia).
    scooter: dict


class PricingEntry(BaseModel):
    category: str
    daily_rate: float


class Pricing(BaseModel):
    currency: str = "PLN"
    min_rental_days: int = MIN_RENTAL_DAYS
    max_rental_days: int = MAX_RENTAL_DAYS
    rates: list[PricingEntry]
