"""Trwały magazyn danych usługi na SQLite (biblioteka standardowa `sqlite3`).

Ten sam plik jest w usługach, które wcześniej trzymały dane tylko w pamięci procesu
(Payment, Insurance, Maintenance, Policy). Restart kontenera nie gubi już płatności,
kaucji ani zleceń, bo plik bazy leży na nazwanym wolumenie (`DATABASE_PATH=/data/...`).

Model danych jest celowo prosty: jedna tabela na rodzaj obiektu, a w niej `id` i dokument
JSON z modelem Pydantic. `Table` zachowuje się jak słownik `{id: model}`, więc logika usług
się nie zmieniła - zamiast `dict` dostaje obiekt, który każdy zapis od razu utrwala.

`Database.transaction()` to blokada i transakcja jednocześnie: kod w bloku `with` widzi
spójny stan (dostęp z wątków HTTP i wątków konsumentów RabbitMQ), a wyjątek wycofuje
wszystkie zapisy z bloku (ROLLBACK). Bez `DATABASE_PATH` baza jest w pamięci (testy).
"""
from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from typing import Generic, TypeVar

from pydantic import BaseModel

M = TypeVar("M", bound=BaseModel)

MEMORY = ":memory:"


class Database:
    """Jedno połączenie SQLite na proces, chronione blokadą (wątki HTTP i konsumentów)."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.getenv("DATABASE_PATH") or MEMORY
        if self.path != MEMORY:
            directory = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(directory, exist_ok=True)
        # isolation_level=None: transakcje otwieramy sami (BEGIN/COMMIT w transaction()).
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        if self.path != MEMORY:
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.RLock()
        self._depth = 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Blok atomowy: zagnieżdżone wywołania należą do transakcji zewnętrznej."""
        with self._lock:
            outer = self._depth == 0
            if outer:
                self._conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if outer:
                    self._conn.execute("ROLLBACK")
                raise
            self._depth -= 1
            if outer:
                self._conn.execute("COMMIT")

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class Table(MutableMapping, Generic[M]):
    """Słownik `{id: model Pydantic}` zapisywany w tabeli `(id INTEGER PRIMARY KEY, body TEXT)`."""

    def __init__(self, db: Database, name: str, model: type[M]) -> None:
        if not name.isidentifier():
            raise ValueError(f"Invalid table name: {name}")
        self.db, self.name, self.model = db, name, model
        db.query(f"CREATE TABLE IF NOT EXISTS {name} (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")

    def __getitem__(self, key: int) -> M:
        rows = self.db.query(f"SELECT body FROM {self.name} WHERE id = ?", (int(key),))
        if not rows:
            raise KeyError(key)
        return self.model.model_validate_json(rows[0][0])

    def __setitem__(self, key: int, value: M) -> None:
        self.db.query(
            f"INSERT INTO {self.name} (id, body) VALUES (?, ?) "
            "ON CONFLICT(id) DO UPDATE SET body = excluded.body",
            (int(key), value.model_dump_json()),
        )

    def __delitem__(self, key: int) -> None:
        if key not in self:
            raise KeyError(key)
        self.db.query(f"DELETE FROM {self.name} WHERE id = ?", (int(key),))

    def __contains__(self, key: object) -> bool:
        if isinstance(key, bool) or not isinstance(key, int):
            return False
        return bool(self.db.query(f"SELECT 1 FROM {self.name} WHERE id = ?", (key,)))

    def __iter__(self) -> Iterator[int]:
        return iter([row[0] for row in self.db.query(f"SELECT id FROM {self.name} ORDER BY id")])

    def __len__(self) -> int:
        return self.db.query(f"SELECT COUNT(*) FROM {self.name}")[0][0]

    def values(self) -> list[M]:  # type: ignore[override] - lista zamiast widoku (jedno zapytanie)
        rows = self.db.query(f"SELECT body FROM {self.name} ORDER BY id")
        return [self.model.model_validate_json(row[0]) for row in rows]


class KeySet:
    """Zbiór kluczy (np. przetworzone `event_id`) w tabeli `(key TEXT PRIMARY KEY)`."""

    def __init__(self, db: Database, name: str) -> None:
        if not name.isidentifier():
            raise ValueError(f"Invalid table name: {name}")
        self.db, self.name = db, name
        db.query(f"CREATE TABLE IF NOT EXISTS {name} (key TEXT PRIMARY KEY)")

    def add(self, key: object) -> None:
        self.db.query(f"INSERT OR IGNORE INTO {self.name} (key) VALUES (?)", (str(key),))

    def discard(self, key: object) -> None:
        self.db.query(f"DELETE FROM {self.name} WHERE key = ?", (str(key),))

    def __contains__(self, key: object) -> bool:
        return bool(self.db.query(f"SELECT 1 FROM {self.name} WHERE key = ?", (str(key),)))

    def __len__(self) -> int:
        return self.db.query(f"SELECT COUNT(*) FROM {self.name}")[0][0]
