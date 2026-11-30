"""Zdarzenia usługi płatności (exchange `pawoom.events`, topic).

- Publikuje PaymentCompleted (routing key `payment.completed`) - LAB5.
- LAB7: odbiera DepositSettled (routing key `insurance.deposit.settled`, kolejka
  `payment.deposit-events`) od INSURANCE-SERVICE: rozliczenie kaucji po przeglądzie
  hulajnogi zamyka płatność i zapisuje kwotę zwrotu dla klienta.
"""
from dataclasses import dataclass
from typing import Any

COMPLETED_EVENT_TYPE = "PaymentCompleted"
COMPLETED_ROUTING_KEY = "payment.completed"

DEPOSIT_QUEUE = "payment.deposit-events"
DEPOSIT_ROUTING_KEY = "insurance.deposit.settled"
DEPOSIT_EVENT_TYPE = "DepositSettled"


class InvalidEventError(ValueError):
    """Zdarzenie bez wymaganych pól albo z błędnymi typami (-> NACK do DLQ, 422)."""


@dataclass(frozen=True)
class DepositSettled:
    event_id: str
    payment_id: int
    insurance_id: int
    deposit_deducted: float
    deposit_refund: float
    amount_due: float
    occurred_at: str | None


def _amount(event: dict[str, Any], name: str) -> float:
    value = event.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise InvalidEventError(f"Field '{name}' must be a non-negative number")
    return round(float(value), 2)


def _positive_int(event: dict[str, Any], name: str) -> int:
    value = event.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidEventError(f"Field '{name}' must be a positive integer")
    return value


def parse_deposit_settled(event: Any) -> DepositSettled | None:
    """Tolerant Reader: wymagane pola rozliczenia, reszta (np. szczegóły szkody) ignorowana."""
    if not isinstance(event, dict):
        raise InvalidEventError("Event must be a JSON object")
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        raise InvalidEventError("Field 'event_id' is required")
    if event.get("event_type", DEPOSIT_EVENT_TYPE) != DEPOSIT_EVENT_TYPE:
        return None
    occurred_at = event.get("occurred_at")
    return DepositSettled(
        event_id=event_id,
        payment_id=_positive_int(event, "payment_id"),
        insurance_id=_positive_int(event, "insurance_id"),
        deposit_deducted=_amount(event, "deposit_deducted"),
        deposit_refund=_amount(event, "deposit_refund"),
        amount_due=_amount(event, "amount_due"),
        occurred_at=occurred_at if isinstance(occurred_at, str) else None,
    )
