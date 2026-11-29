"""Modele Pydantic (kontrakt API).

LAB7: numer seryjny i kategoria S/A/B/C, status `inspection` (przegląd po zwrocie)
i licznik wypożyczeń od ostatniego serwisu.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ScooterStatus = Literal["available", "rented", "inspection", "maintenance"]
SCOOTER_STATUSES: tuple[str, ...] = ("available", "rented", "inspection", "maintenance")

ScooterCategory = Literal["S", "A", "B", "C"]
SCOOTER_CATEGORIES: tuple[str, ...] = ("S", "A", "B", "C")

InspectionResult = Literal["ok", "damaged"]

# Numer seryjny producenta: wielkie litery, cyfry i myślniki, np. "SEG-2024-00017".
SERIAL_NUMBER_PATTERN = r"^[A-Z0-9-]{4,32}$"


class ScooterCreate(BaseModel):
    id: int = Field(gt=0)
    serial_number: str = Field(pattern=SERIAL_NUMBER_PATTERN)
    name: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=100)
    category: ScooterCategory


class Scooter(BaseModel):
    # from_attributes=True pozwala zbudować odpowiedź bezpośrednio z wiersza ORM.
    model_config = ConfigDict(from_attributes=True)

    id: int
    serial_number: str
    name: str
    model: str
    category: ScooterCategory
    status: ScooterStatus = "available"
    rentals_since_service: int = 0


class InspectionResultIn(BaseModel):
    """Wynik przeglądu po zwrocie, zgłaszany przez Maintenance Service."""

    result: InspectionResult


class PaymentSummary(BaseModel):
    """LAB5: podsumowanie płatności hulajnogi (aktualizowane zdarzeniami PaymentCompleted)."""

    model_config = ConfigDict(from_attributes=True)

    scooter_id: int
    paid_payments_count: int = 0
    total_paid_amount: float = 0.0
    last_payment_id: int | None = None
    last_paid_at: str | None = None
