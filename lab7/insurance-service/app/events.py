"""Zdarzenia odbierane przez insurance-service.

Kontrakt: exchange `pawoom.events` (topic). Właścicielem kolejek jest konsument.

- PaymentCompleted (routing key `payment.completed`, kolejka `insurance.payment-events`):
  płatność za wypożyczenie opłacona -> kaucja ubezpieczenia tej płatności `held`.
- InspectionCompleted (LAB7, routing key `maintenance.inspection.completed`,
  kolejka `insurance.inspection-events`): wynik przeglądu po zwrocie hulajnogi ->
  kaucja `returned` (sprawna) albo `retained` (uszkodzona).
"""
from dataclasses import dataclass
from typing import Any

PAYMENT_QUEUE = "insurance.payment-events"
PAYMENT_ROUTING_KEY = "payment.completed"
PAYMENT_EVENT_TYPE = "PaymentCompleted"

INSPECTION_QUEUE = "insurance.inspection-events"
INSPECTION_ROUTING_KEY = "maintenance.inspection.completed"
INSPECTION_EVENT_TYPE = "InspectionCompleted"
INSPECTION_RESULTS = ("ok", "damaged")


class InvalidEventError(ValueError):
    """Zdarzenie bez wymaganych pól albo z błędnymi typami (-> NACK do DLQ, 422)."""


@dataclass(frozen=True)
class PaymentCompleted:
    event_id: str
    scooter_id: int
    payment_id: int
    amount: float


@dataclass(frozen=True)
class InspectionCompleted:
    event_id: str
    scooter_id: int
    job_id: int
    result: str
    # Opis usterki z przeglądu (tylko przy damaged, pole opcjonalne).
    damage_description: str | None = None


def _event_id(event: Any) -> str:
    if not isinstance(event, dict):
        raise InvalidEventError("Event must be a JSON object")
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        raise InvalidEventError("Field 'event_id' is required")
    return event_id


def _positive_int(event: dict[str, Any], name: str) -> int:
    value = event.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidEventError(f"Field '{name}' must be a positive integer")
    return value


def parse_payment_completed(event: dict[str, Any]) -> PaymentCompleted | None:
    """Tolerant Reader: czyta tylko potrzebne pola, nieznane (np. rental_days) ignoruje.

    Zwraca None dla innego `event_type` (zdarzenie nas nie dotyczy - ACK bez skutku).
    """
    event_id = _event_id(event)
    if event.get("event_type", PAYMENT_EVENT_TYPE) != PAYMENT_EVENT_TYPE:
        return None
    amount = event.get("amount")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount <= 0:
        raise InvalidEventError("Field 'amount' must be a positive number")
    return PaymentCompleted(
        event_id=event_id,
        scooter_id=_positive_int(event, "scooter_id"),
        payment_id=_positive_int(event, "payment_id"),
        amount=float(amount),
    )


def parse_inspection_completed(event: dict[str, Any]) -> InspectionCompleted | None:
    event_id = _event_id(event)
    if event.get("event_type", INSPECTION_EVENT_TYPE) != INSPECTION_EVENT_TYPE:
        return None
    result = event.get("result")
    if result not in INSPECTION_RESULTS:
        raise InvalidEventError("Field 'result' must be 'ok' or 'damaged'")
    damage = event.get("damage_description")
    return InspectionCompleted(
        event_id=event_id,
        scooter_id=_positive_int(event, "scooter_id"),
        job_id=_positive_int(event, "job_id"),
        result=result,
        damage_description=damage[:500] if isinstance(damage, str) and damage.strip() else None,
    )
