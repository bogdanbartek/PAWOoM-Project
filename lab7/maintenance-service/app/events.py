"""LAB7: zdarzenia usługi serwisowej (exchange `pawoom.events`, topic).

- Odbiera ScooterReturned (routing key `scooter.returned`, kolejka `maintenance.scooter-events`)
  od SCOOTER-SERVICE i tworzy z niego zlecenie przeglądu.
- Publikuje InspectionCompleted (routing key `maintenance.inspection.completed`), które
  odbiera INSURANCE-SERVICE i na jego podstawie rozlicza kaucję.

LAB7 (sens biznesowy): dane wypożyczenia (payment_id, dni spóźnienia) przechodzą
ze ScooterReturned przez zlecenie przeglądu do InspectionCompleted, razem z kosztem naprawy.
Ubezpieczenie dostaje więc komplet danych w jednym zdarzeniu i nie zależy od kolejności
dostarczenia dwóch różnych zdarzeń.
"""
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

RETURNED_QUEUE = "maintenance.scooter-events"
RETURNED_ROUTING_KEY = "scooter.returned"
RETURNED_EVENT_TYPE = "ScooterReturned"

INSPECTION_ROUTING_KEY = "maintenance.inspection.completed"
INSPECTION_EVENT_TYPE = "InspectionCompleted"


class InvalidEventError(ValueError):
    """Zdarzenie bez wymaganych pól albo z błędnymi typami (-> NACK do DLQ, 422)."""


@dataclass(frozen=True)
class ScooterReturned:
    event_id: str
    scooter_id: int
    serial_number: str | None
    payment_id: int | None = None
    late_days: int = 0


def parse_scooter_returned(event: dict[str, Any]) -> ScooterReturned | None:
    """Tolerant Reader: wymagane `event_id` i `scooter_id`, reszta opcjonalna."""
    if not isinstance(event, dict):
        raise InvalidEventError("Event must be a JSON object")
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        raise InvalidEventError("Field 'event_id' is required")
    if event.get("event_type", RETURNED_EVENT_TYPE) != RETURNED_EVENT_TYPE:
        return None
    scooter_id = event.get("scooter_id")
    if isinstance(scooter_id, bool) or not isinstance(scooter_id, int) or scooter_id <= 0:
        raise InvalidEventError("Field 'scooter_id' must be a positive integer")
    serial = event.get("serial_number")
    payment_id = event.get("payment_id")
    if payment_id is not None and (isinstance(payment_id, bool) or not isinstance(payment_id, int) or payment_id <= 0):
        raise InvalidEventError("Field 'payment_id' must be a positive integer")
    late_days = event.get("late_days") or 0
    if isinstance(late_days, bool) or not isinstance(late_days, int) or late_days < 0:
        raise InvalidEventError("Field 'late_days' must be a non-negative integer")
    return ScooterReturned(event_id, scooter_id, serial if isinstance(serial, str) else None, payment_id, late_days)


def build_inspection_completed(job, scooter_status: str | None) -> dict:
    return {
        "event_id": f"evt-{uuid.uuid4().hex[:12]}",
        "event_type": INSPECTION_EVENT_TYPE,
        "job_id": job.id,
        "scooter_id": job.scooter_id,
        "result": job.result,
        # Opis usterki z przeglądu (tylko przy damaged); konsument może go pominąć (Tolerant Reader).
        "damage_description": job.damage_description,
        # LAB7: koszt naprawy, wypożyczenie i dni spóźnienia - podstawa rozliczenia kaucji.
        "repair_cost": job.repair_cost,
        "payment_id": job.payment_id,
        "late_days": job.late_days,
        "scooter_status": scooter_status,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }
