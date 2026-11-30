"""Modele Pydantic (kontrakt API) usługi ubezpieczeń.

LAB7: ubezpieczenie dotyczy konkretnego wypożyczenia (płatności). Warunki (stawka, kaucja,
limit odszkodowania) pochodzą z polisy w katalogu POLICY-SERVICE, a kaucja jest rozliczana
po przeglądzie hulajnogi w MAINTENANCE-SERVICE (koszt naprawy, dni spóźnienia).
"""
from typing import Literal

from pydantic import BaseModel, Field

InsuranceStatus = Literal["active", "cancelled"]
# awaiting_payment -> held (po PaymentCompleted)
#   -> returned / partially_returned / retained (po InspectionCompleted, wg rozliczenia)
# awaiting_payment -> cancelled (anulowanie przed płatnością)
DepositStatus = Literal["awaiting_payment", "held", "returned", "partially_returned", "retained", "cancelled"]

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


class Settlement(BaseModel):
    """Rozliczenie kaucji po przeglądzie (patrz settlement.py)."""

    repair_cost: float
    late_days: int
    late_fee: float
    # Szkoda: część klienta (z kaucji), część ubezpieczyciela (do limitu polisy), reszta ponad limit.
    customer_damage_share: float
    insurer_payout: float
    uncovered_damage: float
    # Kaucja: ile potrącono, ile wraca do klienta i ile klient musi dopłacić.
    deposit_deducted: float
    deposit_refund: float
    amount_due: float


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
    max_coverage_pln: float = 0.0
    # Dane wypożyczenia z PAYMENT-SERVICE (do opłaty za przetrzymanie).
    rental_days: int = 0
    daily_rate: float = 0.0
    rental_amount: float
    premium: float
    deposit_amount: float
    # Do zapłaty przez klienta: wypożyczenie + składka + kaucja (pobiera PAYMENT-SERVICE).
    total_due: float
    insured: InsuredPerson
    status: InsuranceStatus = "active"
    deposit_status: DepositStatus = "awaiting_payment"
    inspection_job_id: int | None = None
    inspection_result: str | None = None
    # Opis usterki z przeglądu - uzasadnienie potrącenia z kaucji.
    damage_description: str | None = None
    settlement: Settlement | None = None


class InsuranceDetails(BaseModel):
    insurance: Insurance
    # Aktualne dane płatności i hulajnogi pobrane z PAYMENT-SERVICE w chwili żądania.
    payment: dict
    scooter: dict
