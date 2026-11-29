"""Repozytorium hulajnóg: jedyne miejsce, które czyta i zapisuje tabelę `scooters`.

Każda operacja otwiera własną sesję i zamyka ją po zakończeniu.
Kolejność w operacjach zapisu: odczyt stanu -> sprawdzenie reguły -> zmiana -> commit.
Wyjątek rzucony wewnątrz `sessions.begin()` powoduje rollback, więc odrzucona
operacja nie zostawia częściowo zmienionych danych.

LAB7 - cykl życia hulajnogi:
    available --rent--> rented --return--> inspection --wynik przeglądu--> available
                                                                      +--> maintenance --serwis--> available
Do `maintenance` hulajnoga trafia, gdy przegląd wykazał uszkodzenie albo gdy od ostatniego
serwisu minęło N wypożyczeń (serwis okresowy).
"""
from typing import Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.db_models import ScooterRow
from app.models import Scooter, ScooterCreate


class ScooterNotFoundError(LookupError):
    """Hulajnoga o podanym id nie istnieje (-> 404)."""


class DuplicateScooterError(ValueError):
    """Hulajnoga o podanym id albo numerze seryjnym już istnieje (-> 409)."""


class ScooterStateError(ValueError):
    """Naruszenie reguły biznesowej: niedozwolone przejście statusu (-> 409)."""


class ScooterRepository:
    def __init__(self, sessions: sessionmaker, service_interval: int = 3):
        if service_interval <= 0:
            raise ValueError("Service interval must be positive")
        self.sessions = sessions
        self.service_interval = service_interval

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

    def rent(self, scooter_id: int) -> Scooter:
        with self.sessions.begin() as db:
            row = self._get_row(db, scooter_id)
            self._require(row, "available", "Scooter is not available for rental")
            row.status = "rented"
            return Scooter.model_validate(row)

    def return_scooter(self, scooter_id: int, on_returned: Callable[[Scooter], None]) -> Scooter:
        """rented -> inspection. `on_returned` (publikacja ScooterReturned) działa PRZED commitem:
        jego wyjątek wycofuje zmianę, więc nie ma zwróconej hulajnogi bez zdarzenia."""
        with self.sessions.begin() as db:
            row = self._get_row(db, scooter_id)
            self._require(row, "rented", "Scooter is not currently rented")
            row.status = "inspection"
            row.rentals_since_service += 1
            result = Scooter.model_validate(row)
            on_returned(result)
        return result  # commit nastąpił przy wyjściu z bloku begin()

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
