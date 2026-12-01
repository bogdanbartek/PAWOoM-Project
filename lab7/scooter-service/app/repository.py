"""Repozytorium hulajnóg: jedyne miejsce, które czyta i zapisuje tabelę `scooters`.

Każda operacja otwiera własną sesję i zamyka ją po zakończeniu.
Kolejność w operacjach zapisu: odczyt stanu -> sprawdzenie reguły -> zmiana -> commit.
Wyjątek rzucony wewnątrz `sessions.begin()` powoduje rollback, więc odrzucona
operacja nie zostawia częściowo zmienionych danych.

LAB7 - cykl życia hulajnogi:
    available --reserve--> reserved --PaymentCompleted--> rented --return--> inspection
        ^          (wygasa po czasie / release)                                   |
        +---------------------------------------- wynik przeglądu ---------------+--> available
                                                                                  +--> maintenance --serwis--> available
Do `maintenance` hulajnoga trafia, gdy przegląd wykazał uszkodzenie albo gdy od ostatniego
serwisu minęło N wypożyczeń (serwis okresowy).

Rezerwacja zamyka wyścig "dwóch klientów płaci za tę samą hulajnogę": tylko jedna płatność
może ją zarezerwować, a wypożyczenie zaczyna się samo po zdarzeniu PaymentCompleted.
"""
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db_models import ScooterRow
from app.models import Scooter, ScooterCreate, ScooterUpdate


class ScooterNotFoundError(LookupError):
    """Hulajnoga o podanym id nie istnieje (-> 404)."""


class DuplicateScooterError(ValueError):
    """Hulajnoga o podanym id albo numerze seryjnym już istnieje (-> 409)."""


class ScooterStateError(ValueError):
    """Naruszenie reguły biznesowej: niedozwolone przejście statusu (-> 409)."""


@dataclass(frozen=True)
class ReturnInfo:
    """Dane zwrotu dla zdarzenia ScooterReturned (opóźnienie liczone względem terminu)."""

    payment_id: int | None
    rented_at: str | None
    due_at: str | None
    returned_at: str
    late_days: int


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


class ScooterRepository:
    def __init__(self, sessions: sessionmaker, service_interval: int = 3, day_seconds: int = 86400,
                 clock: Callable[[], datetime] = _utc_now):
        if service_interval <= 0:
            raise ValueError("Service interval must be positive")
        if day_seconds <= 0:
            raise ValueError("Day length must be positive")
        self.sessions = sessions
        self.service_interval = service_interval
        # Długość "doby" wypożyczenia w sekundach (86400; na pokazie można ją skrócić zmienną env).
        self.day_seconds = day_seconds
        self.clock = clock  # testy podmieniają zegar, żeby sprawdzić zwrot po terminie

    def expire_reservations(self) -> list[int]:
        """Rezerwacje po terminie wracają do `available` (wygasanie przy odczycie, bez osobnego zadania)."""
        now = _iso(self.clock())
        with self.sessions.begin() as db:
            rows = db.scalars(
                select(ScooterRow).where(ScooterRow.status == "reserved", ScooterRow.reserved_until < now)
            ).all()
            for row in rows:
                self._clear_reservation(row)
                row.status = "available"
            return [row.id for row in rows]

    def list_all(self, status: str | None = None, category: str | None = None) -> list[Scooter]:
        query = select(ScooterRow).order_by(ScooterRow.id)
        if status is not None:
            query = query.where(ScooterRow.status == status)
        if category is not None:
            query = query.where(ScooterRow.category == category)
        with self.sessions() as db:
            return [Scooter.model_validate(row) for row in db.scalars(query).all()]

    def get(self, scooter_id: int) -> Scooter:
        with self.sessions() as db:
            row = db.get(ScooterRow, scooter_id)
            if row is None:
                raise ScooterNotFoundError(scooter_id)
            return Scooter.model_validate(row)

    def get_by_serial(self, serial_number: str) -> Scooter:
        with self.sessions() as db:
            row = db.scalars(
                select(ScooterRow).where(ScooterRow.serial_number == serial_number)
            ).first()
            if row is None:
                raise ScooterNotFoundError(serial_number)
            return Scooter.model_validate(row)

    def create(self, data: ScooterCreate) -> Scooter:
        try:
            with self.sessions.begin() as db:
                if db.get(ScooterRow, data.id) is not None:
                    raise DuplicateScooterError("Scooter with this ID already exists")
                serial_taken = db.scalars(
                    select(ScooterRow.id).where(ScooterRow.serial_number == data.serial_number)
                ).first()
                if serial_taken is not None:
                    raise DuplicateScooterError("Scooter with this serial number already exists")
                row = ScooterRow(**data.model_dump(), status="available", rentals_since_service=0)
                db.add(row)
                db.flush()
                return Scooter.model_validate(row)
        except IntegrityError as exc:
            # Gdy dwa żądania jednocześnie przejdą sprawdzenie powyżej, unikalność
            # w bazie (klucz główny, UNIQUE serial_number) odrzuci drugie - mapujemy to na 409.
            raise DuplicateScooterError("Scooter with this ID or serial number already exists") from exc

    def update(self, scooter_id: int, data: ScooterUpdate) -> Scooter:
        """Edycja danych katalogowych. Kategoria (wpływa na cenę i kaucję) jest zablokowana,
        gdy hulajnoga jest zarezerwowana albo wypożyczona."""
        try:
            with self.sessions.begin() as db:
                row = self._get_row(db, scooter_id)
                if data.category != row.category and row.status in ("reserved", "rented"):
                    raise ScooterStateError("Cannot change category of a reserved or rented scooter")
                taken = db.scalars(
                    select(ScooterRow.id).where(
                        ScooterRow.serial_number == data.serial_number, ScooterRow.id != scooter_id)
                ).first()
                if taken is not None:
                    raise DuplicateScooterError("Scooter with this serial number already exists")
                row.serial_number, row.name = data.serial_number, data.name
                row.model, row.category = data.model, data.category
                db.flush()
                return Scooter.model_validate(row)
        except IntegrityError as exc:
            raise DuplicateScooterError("Scooter with this serial number already exists") from exc

    def delete(self, scooter_id: int) -> None:
        """Usunięcie możliwe tylko dla hulajnogi dostępnej (nie w trakcie rezerwacji, wypożyczenia, przeglądu ani serwisu)."""
        with self.sessions.begin() as db:
            row = self._get_row(db, scooter_id)
            if row.status != "available":
                raise ScooterStateError(f"Cannot delete scooter in status '{row.status}' (must be 'available')")
            db.delete(row)

    def reserve(self, scooter_id: int, payment_id: int, minutes: int) -> Scooter:
        """available -> reserved dla jednej płatności. Ponowienie dla tej samej płatności jest idempotentne."""
        with self.sessions.begin() as db:
            row = self._get_row(db, scooter_id)
            self._expire_row(row)
            if row.status == "reserved" and row.reserved_payment_id == payment_id:
                return Scooter.model_validate(row)
            if row.status == "reserved":
                raise ScooterStateError("Scooter is reserved by another customer")
            self._require(row, "available", "Scooter is not available for rental")
            row.status = "reserved"
            row.reserved_payment_id = payment_id
            row.reserved_until = _iso(self.clock() + timedelta(minutes=minutes))
            return Scooter.model_validate(row)

    def release(self, scooter_id: int, payment_id: int) -> Scooter:
        """reserved -> available (anulowanie płatności). Tylko płatność, która zarezerwowała."""
        with self.sessions.begin() as db:
            row = self._get_row(db, scooter_id)
            self._expire_row(row)
            if row.status != "reserved" or row.reserved_payment_id != payment_id:
                raise ScooterStateError("Scooter is not reserved for this payment")
            self._clear_reservation(row)
            row.status = "available"
            return Scooter.model_validate(row)

    def start_rental_in(self, db, scooter_id: int, payment_id: int, rental_days: int) -> str:
        """reserved -> rented po PaymentCompleted (w transakcji konsumenta). Zwraca wynik dla logu.

        Wypożyczenie startuje także po wygaśnięciu rezerwacji, jeśli nikt inny jej nie przejął:
        zdarzenie mogło przyjść chwilę po terminie, a płatność została już przyjęta.
        """
        row = self._get_row(db, scooter_id)
        if row.status == "rented" and row.rental_payment_id == payment_id:
            return "already_rented"
        if row.status != "reserved" or row.reserved_payment_id != payment_id:
            return "conflict"  # hulajnoga w innym stanie - opisane w README (ograniczenia)
        now = self.clock()
        self._clear_reservation(row)
        row.status = "rented"
        row.rental_payment_id = payment_id
        row.rented_at = _iso(now)
        row.rental_due_at = _iso(now + timedelta(seconds=rental_days * self.day_seconds))
        return "rented"

    def rent(self, scooter_id: int) -> Scooter:
        """Ręczne wydanie dostępnej hulajnogi przez obsługę (bez płatności i bez terminu zwrotu)."""
        with self.sessions.begin() as db:
            row = self._get_row(db, scooter_id)
            self._expire_row(row)
            self._require(row, "available", "Scooter is not available for rental")
            row.status = "rented"
            return Scooter.model_validate(row)

    def return_scooter(self, scooter_id: int, on_returned: Callable[[Scooter, ReturnInfo], None]) -> Scooter:
        """rented -> inspection. `on_returned` (publikacja ScooterReturned) działa PRZED commitem:
        jego wyjątek wycofuje zmianę, więc nie ma zwróconej hulajnogi bez zdarzenia."""
        with self.sessions.begin() as db:
            row = self._get_row(db, scooter_id)
            self._require(row, "rented", "Scooter is not currently rented")
            now = self.clock()
            info = ReturnInfo(
                payment_id=row.rental_payment_id,
                rented_at=row.rented_at,
                due_at=row.rental_due_at,
                returned_at=_iso(now),
                late_days=self._late_days(row.rental_due_at, now),
            )
            row.status = "inspection"
            row.rentals_since_service += 1
            row.rental_payment_id = row.rented_at = row.rental_due_at = None
            result = Scooter.model_validate(row)
            on_returned(result, info)
        return result  # commit nastąpił przy wyjściu z bloku begin()

    def _late_days(self, due_at: str | None, now: datetime) -> int:
        """Każda rozpoczęta doba po terminie to jeden dzień opóźnienia."""
        if due_at is None:
            return 0
        late_seconds = (now - datetime.fromisoformat(due_at)).total_seconds()
        return math.ceil(late_seconds / self.day_seconds) if late_seconds > 0 else 0

    def apply_inspection_result(self, scooter_id: int, result: str) -> Scooter:
        """inspection -> available, albo maintenance (uszkodzenie lub serwis okresowy)."""
        with self.sessions.begin() as db:
            row = self._get_row(db, scooter_id)
            self._require(row, "inspection", "Scooter is not waiting for inspection")
            service_due = row.rentals_since_service >= self.service_interval
            row.status = "maintenance" if result == "damaged" or service_due else "available"
            return Scooter.model_validate(row)

    def complete_service(self, scooter_id: int) -> Scooter:
        """maintenance -> available, licznik wypożyczeń od serwisu wraca do zera."""
        with self.sessions.begin() as db:
            row = self._get_row(db, scooter_id)
            self._require(row, "maintenance", "Scooter is not in maintenance")
            row.status = "available"
            row.rentals_since_service = 0
            return Scooter.model_validate(row)

    def _expire_row(self, row: ScooterRow) -> None:
        if row.status == "reserved" and row.reserved_until is not None and row.reserved_until < _iso(self.clock()):
            self._clear_reservation(row)
            row.status = "available"

    @staticmethod
    def _clear_reservation(row: ScooterRow) -> None:
        row.reserved_payment_id = None
        row.reserved_until = None

    @staticmethod
    def _get_row(db, scooter_id: int) -> ScooterRow:
        row = db.get(ScooterRow, scooter_id)  # 1. odczyt stanu
        if row is None:
            raise ScooterNotFoundError(scooter_id)
        return row

    @staticmethod
    def _require(row: ScooterRow, status: str, error: str) -> None:
        if row.status != status:  # 2. reguła biznesowa
            raise ScooterStateError(error)
