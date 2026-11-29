"""Modele Pydantic (kontrakt API) usługi płatności.

LAB7: klient podaje liczbę dni wypożyczenia, a kwotę liczy usługa
(dni × stawka dzienna kategorii hulajnogi, patrz pricing.py).
"""
from typing import Literal

from pydantic import BaseModel, Field

from app.pricing import MAX_RENTAL_DAYS, MIN_RENTAL_DAYS

PaymentStatus = Literal["pending", "paid"]


class PaymentCreate(BaseModel):
    id: int = Field(gt=0)
    # Tylko odniesienie do hulajnogi - jej dane należą do Scooter Rental Service.
    scooter_id: int = Field(gt=0)
    rental_days: int = Field(ge=MIN_RENTAL_DAYS, le=MAX_RENTAL_DAYS)


class Payment(BaseModel):
    id: int
    scooter_id: int
    # Kopia kategorii i stawki z chwili utworzenia płatności: późniejsza zmiana cennika
    # nie zmienia kwoty już wystawionej płatności.
    category: str
    rental_days: int
    daily_rate: float
    amount: float
    status: PaymentStatus = "pending"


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
