"""Modele Pydantic (kontrakt API) usługi polis."""
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Category = Literal["S", "A", "B", "C"]


class Deposits(BaseModel):
    """Kaucja (zł) wymagana przez polisę, osobno dla każdej kategorii hulajnogi."""

    S: float = Field(ge=0)
    A: float = Field(ge=0)
    B: float = Field(ge=0)
    C: float = Field(ge=0)


class PolicyCreate(BaseModel):
    id: int = Field(gt=0)
    provider: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=100)
    # Warunki ubezpieczenia w formie tekstu (zakres, wyłączenia, udział własny).
    conditions: str = Field(min_length=1, max_length=2000)
    # Składka w procentach kwoty wypożyczenia.
    rate_percent: float = Field(gt=0, le=100)
    deposits: Deposits
    covered_categories: list[Category] = Field(min_length=1)
    # Górna granica odszkodowania za jedno zdarzenie.
    max_coverage_pln: float = Field(gt=0)

    @field_validator("covered_categories")
    @classmethod
    def unique_sorted(cls, value: list[str]) -> list[str]:
        order = "SABC"
        return sorted(set(value), key=order.index)


class Policy(PolicyCreate):
    active: bool = True


class Quote(BaseModel):
    """Wycena polisy dla konkretnego wypożyczenia (używa jej INSURANCE-SERVICE)."""

    policy_id: int
    policy_name: str
    provider: str
    category: Category
    amount: float
    rate_percent: float
    premium: float
    deposit: float
    # LAB7: limit odszkodowania - INSURANCE-SERVICE kopiuje go do umowy i używa przy rozliczeniu szkody.
    max_coverage_pln: float
