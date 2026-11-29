"""Modele Pydantic (kontrakt API) usługi ubezpieczeń.

LAB7: ubezpieczenie dotyczy konkretnego wypożyczenia (płatności). Warunki (stawka, kaucja)
pochodzą z polisy w katalogu POLICY-SERVICE, a kaucja wraca do klienta po przeglądzie
hulajnogi w MAINTENANCE-SERVICE.
"""
from typing import Literal

from pydantic import BaseModel, Field

InsuranceStatus = Literal["active", "cancelled"]
# awaiting_payment -> held (po PaymentCompleted) -> returned / retained (po InspectionCompleted)
# awaiting_payment -> cancelled (anulowanie przed płatnością)
DepositStatus = Literal["awaiting_payment", "held", "returned", "retained", "cancelled"]

EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
PHONE_PATTERN = r"^\+?[0-9 ]{9,15}$"


class InsuredPerson(BaseModel):
    """Osoba ubezpieczająca - jej kaucję usługa przechowuje do przeglądu hulajnogi."""

    first_name: str = Field(min_length=1, max_length=50)
    last_name: str = Field(min_length=1, max_length=50)
    email: str = Field(max_length=254, pattern=EMAIL_PATTERN)
    phone: str = Field(pattern=PHONE_PATTERN)


class InsuranceCreate(BaseModel):
    id: int = Field(gt=0)
    # Wypożyczenie (płatność w PAYMENT-SERVICE) - z niego pochodzi hulajnoga, kategoria i kwota.
    payment_id: int = Field(gt=0)
    # Polisa z katalogu POLICY-SERVICE.
    policy_id: int = Field(gt=0)
    insured: InsuredPerson


class Insurance(BaseModel):
    id: int
    payment_id: int
    scooter_id: int
    category: str
    # Kopia warunków z chwili zawarcia: późniejsza zmiana katalogu nie zmienia umowy.
    policy_id: int
    policy_name: str
    provider: str
    rate_percent: float
    rental_amount: float
    premium: float
    deposit_amount: float
    # Do zapłaty przez klienta: wypożyczenie + składka + kaucja.
    total_due: float
    insured: InsuredPerson
    status: InsuranceStatus = "active"
    deposit_status: DepositStatus = "awaiting_payment"
    inspection_job_id: int | None = None
    inspection_result: str | None = None
    # Opis usterki z przeglądu - uzasadnienie zatrzymania kaucji.
    damage_description: str | None = None


class InsuranceDetails(BaseModel):
    insurance: Insurance
    # Aktualne dane płatności i hulajnogi pobrane z PAYMENT-SERVICE w chwili żądania.
    payment: dict
    scooter: dict
