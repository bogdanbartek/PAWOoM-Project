"""Zdarzenia odbierane przez insurance-service.

Kontrakt: exchange `pawoom.events` (topic). Właścicielem kolejek jest konsument.

- PaymentCompleted (routing key `payment.completed`, kolejka `insurance.payment-events`):
  płatność za wypożyczenie opłacona -> kaucja ubezpieczenia tej płatności `held`.
- InspectionCompleted (LAB7, routing key `maintenance.inspection.completed`,
  kolejka `insurance.inspection-events`): wynik przeglądu po zwrocie hulajnogi ->
  rozliczenie kaucji (koszt naprawy, dni spóźnienia, limit polisy).
- Publikuje DepositSettled (LAB7, routing key `insurance.deposit.settled`): rozliczenie kaucji,
  które PAYMENT-SERVICE zapisuje jako zwrot dla klienta i zamyka płatność.
"""
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

PAYMENT_QUEUE = "insurance.payment-events"
PAYMENT_ROUTING_KEY = "payment.completed"
PAYMENT_EVENT_TYPE = "PaymentCompleted"

INSPECTION_QUEUE = "insurance.inspection-events"
INSPECTION_ROUTING_KEY = "maintenance.inspection.completed"
INSPECTION_EVENT_TYPE = "InspectionCompleted"
INSPECTION_RESULTS = ("ok", "damaged")

DEPOSIT_ROUTING_KEY = "insurance.deposit.settled"
DEPOSIT_EVENT_TYPE = "DepositSettled"


class InvalidEventError(ValueError):
    """Zdarzenie bez wymaganych pól albo z błędnymi typami (-> NACK do DLQ, 422)."""


@dataclass(frozen=True)
class PaymentCompleted:
    event_id: str
    scooter_id: int
    payment_id: int
    amount: float
    insurance_id: int | None = None


@dataclass(frozen=True)
class InspectionCompleted:
    event_id: str
    scooter_id: int
    job_id: int
    result: str
    # Opis usterki z przeglądu (tylko przy damaged, pole opcjonalne).
    damage_description: str | None = None
    # LAB7: wypożyczenie, którego dotyczy przegląd (None u starszego producenta).
    payment_id: int | None = None
    # LAB7: koszt naprawy z przeglądu (None przy damaged = koszt nieznany, starszy producent).
    repair_cost: float | None = None
    late_days: int = 0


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
    insurance_id = event.get("insurance_id")
    return PaymentCompleted(
        event_id=event_id,
        scooter_id=_positive_int(event, "scooter_id"),
        payment_id=_positive_int(event, "payment_id"),
        amount=float(amount),
        insurance_id=_positive_int(event, "insurance_id") if insurance_id is not None else None,
    )


def parse_inspection_completed(event: dict[str, Any]) -> InspectionCompleted | None:
    event_id = _event_id(event)
    if event.get("event_type", INSPECTION_EVENT_TYPE) != INSPECTION_EVENT_TYPE:
        return None
    result = event.get("result")
    if result not in INSPECTION_RESULTS:
        raise InvalidEventError("Field 'result' must be 'ok' or 'damaged'")
    damage = event.get("damage_description")
    payment_id = event.get("payment_id")
    repair_cost = event.get("repair_cost")
    if repair_cost is not None and (
        isinstance(repair_cost, bool) or not isinstance(repair_cost, (int, float)) or repair_cost < 0
    ):
        raise InvalidEventError("Field 'repair_cost' must be a non-negative number")
    late_days = event.get("late_days", 0)
    if late_days is None:
        late_days = 0
    if isinstance(late_days, bool) or not isinstance(late_days, int) or late_days < 0:
        raise InvalidEventError("Field 'late_days' must be a non-negative integer")
    return InspectionCompleted(
        event_id=event_id,
        scooter_id=_positive_int(event, "scooter_id"),
        job_id=_positive_int(event, "job_id"),
        result=result,
        damage_description=damage[:500] if isinstance(damage, str) and damage.strip() else None,
        payment_id=_positive_int(event, "payment_id") if payment_id is not None else None,
        repair_cost=float(repair_cost) if repair_cost is not None and result == "damaged" else None,
        late_days=late_days,
    )


def build_deposit_settled(insurance, settlement) -> dict[str, Any]:
    """Treść zdarzenia DepositSettled (kontrakt dla PAYMENT-SERVICE)."""
    return {
        "event_id": f"evt-{uuid.uuid4().hex[:12]}",
        "event_type": DEPOSIT_EVENT_TYPE,
        "insurance_id": insurance.id,
        "payment_id": insurance.payment_id,
        "scooter_id": insurance.scooter_id,
        "deposit": insurance.deposit_amount,
        "deposit_deducted": settlement.deposit_deducted,
        "deposit_refund": settlement.deposit_refund,
        "amount_due": settlement.amount_due,
        # Szczegóły dla odbiorców, którzy chcą je pokazać (Tolerant Reader po drugiej stronie).
        "settlement": settlement.model_dump(),
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }
