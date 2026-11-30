"""Zdarzenia usługi floty.

LAB5: konsument zdarzeń PaymentCompleted (producent: PAYMENT-SERVICE).
Kontrakt: exchange `pawoom.events` (topic), routing key `payment.completed`,
kolejka `scooter.payment-events` (durable). Właścicielem kolejki jest konsument.

LAB7: producent zdarzenia ScooterReturned (routing key `scooter.returned`), które odbiera
MAINTENANCE-SERVICE i tworzy z niego zlecenie przeglądu.

LAB7 (sens biznesowy): PaymentCompleted sam rozpoczyna wypożyczenie zarezerwowanej hulajnogi
(reserved -> rented, termin zwrotu = teraz + rental_days). Klient nie woła już osobno /rent.
ScooterReturned niesie płatność i liczbę dni opóźnienia - na tej podstawie ubezpieczenie
nalicza opłatę za przetrzymanie.
"""
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db_models import ProcessedEventRow, ScooterPaymentStatsRow, ScooterRow
from app.models import PaymentSummary
from app.repository import ScooterNotFoundError

QUEUE_NAME = "scooter.payment-events"
ROUTING_KEY = "payment.completed"
EVENT_TYPE = "PaymentCompleted"

RETURNED_ROUTING_KEY = "scooter.returned"
RETURNED_EVENT_TYPE = "ScooterReturned"


def build_scooter_returned(scooter, info) -> dict[str, Any]:
    """Treść zdarzenia ScooterReturned (kontrakt dla MAINTENANCE-SERVICE)."""
    return {
        "event_id": f"evt-{uuid.uuid4().hex[:12]}",
        "event_type": RETURNED_EVENT_TYPE,
        "scooter_id": scooter.id,
        "serial_number": scooter.serial_number,
        "category": scooter.category,
        "rentals_since_service": scooter.rentals_since_service,
        # Wypożyczenie, którego dotyczy zwrot (None przy ręcznym wydaniu przez obsługę).
        "payment_id": info.payment_id,
        "rented_at": info.rented_at,
        "due_at": info.due_at,
        "returned_at": info.returned_at,
        "late_days": info.late_days,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }


class InvalidEventError(ValueError):
    """Zdarzenie bez wymaganych pól albo z błędnymi typami (-> NACK, 422)."""


@dataclass(frozen=True)
class PaymentCompleted:
    event_id: str
    scooter_id: int
    payment_id: int
    amount: float
    occurred_at: str | None
    # LAB7: liczba opłaconych dni; bez niej (stary producent) wypożyczenie nie startuje samo.
    rental_days: int | None = None


def _positive_int(event: dict[str, Any], name: str) -> int:
    value = event.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidEventError(f"Field '{name}' must be a positive integer")
    return value


def parse_payment_completed(event: dict[str, Any]) -> PaymentCompleted | None:
    """Tolerant Reader: czyta tylko potrzebne pola, nieznane ignoruje.

    Zwraca None dla innego `event_type` (zdarzenie nas nie dotyczy - ACK bez skutku).
    """
    if not isinstance(event, dict):
        raise InvalidEventError("Event must be a JSON object")
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 64:
        raise InvalidEventError("Field 'event_id' is required")
    event_type = event.get("event_type", EVENT_TYPE)
    if event_type != EVENT_TYPE:
        return None
    amount = event.get("amount")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount <= 0:
        raise InvalidEventError("Field 'amount' must be a positive number")
    occurred_at = event.get("occurred_at")
    rental_days = event.get("rental_days")
    if rental_days is not None:
        rental_days = _positive_int(event, "rental_days")
    return PaymentCompleted(
        event_id=event_id,
        scooter_id=_positive_int(event, "scooter_id"),
        payment_id=_positive_int(event, "payment_id"),
        amount=float(amount),
        occurred_at=occurred_at if isinstance(occurred_at, str) else None,
        rental_days=rental_days,
    )


class PaymentEventRepository:
    """Jedyne miejsce zapisu tabel `scooter_payment_stats` i `processed_events`."""

    def __init__(self, sessions: sessionmaker, scooters=None):
        self.sessions = sessions
        # ScooterRepository: start wypożyczenia w tej samej transakcji co statystyki.
        self.scooters = scooters

    def summary(self, scooter_id: int) -> PaymentSummary:
        with self.sessions() as db:
            if db.get(ScooterRow, scooter_id) is None:
                raise ScooterNotFoundError(scooter_id)
            stats = db.get(ScooterPaymentStatsRow, scooter_id)
            if stats is None:
                return PaymentSummary(scooter_id=scooter_id)
            return PaymentSummary.model_validate(stats)

    def apply_payment_completed(self, event: PaymentCompleted) -> str | None:
        """Jedna transakcja: sprawdzenie duplikatu -> zmiana stanu -> zapis event_id -> commit.

        Zwraca None dla duplikatu, a po zastosowaniu wynik startu wypożyczenia:
        "rented", "already_rented", "conflict" albo "no_rental" (zdarzenie bez rental_days).
        """
        try:
            with self.sessions.begin() as db:
                if db.get(ProcessedEventRow, event.event_id) is not None:
                    return None  # duplikat: bez ponownej zmiany (wywołujący i tak wyśle ACK)
                if db.get(ScooterRow, event.scooter_id) is None:
                    raise ScooterNotFoundError(event.scooter_id)
                stats = db.get(ScooterPaymentStatsRow, event.scooter_id)
                if stats is None:
                    stats = ScooterPaymentStatsRow(
                        scooter_id=event.scooter_id, paid_payments_count=0, total_paid_amount=0.0
                    )
                    db.add(stats)
                stats.paid_payments_count += 1
                stats.total_paid_amount = round(stats.total_paid_amount + event.amount, 2)
                stats.last_payment_id = event.payment_id
                stats.last_paid_at = event.occurred_at
                rental = "no_rental"
                if event.rental_days is not None and self.scooters is not None:
                    rental = self.scooters.start_rental_in(
                        db, event.scooter_id, event.payment_id, event.rental_days
                    )
                db.add(
                    ProcessedEventRow(
                        event_id=event.event_id,
                        event_type=EVENT_TYPE,
                        processed_at=datetime.now(timezone.utc).isoformat(),
                    )
                )
            return rental  # commit nastąpił przy wyjściu z bloku begin()
        except IntegrityError:
            # Dwóch konsumentów jednocześnie z tym samym event_id: klucz główny
            # odrzucił drugi zapis, cała jego transakcja została wycofana.
            return None

    def processed_count(self) -> int:
        with self.sessions() as db:
            return db.scalar(select(func.count()).select_from(ProcessedEventRow))
