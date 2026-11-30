from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    if dbapi_connection.__class__.__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def upgrade_schema(engine) -> None:
    """LAB7: przebudowa tabeli `scooters` z wcześniejszej wersji (bez utraty danych).

    SQLite nie zmienia ograniczeń CHECK przez ALTER TABLE, a nowy status `reserved` wymaga
    nowego CHECK. Stara tabela dostaje inną nazwę, create_all tworzy nową, wiersze są kopiowane.
    `legacy_alter_table=ON` sprawia, że klucz obcy w `scooter_payment_stats` dalej wskazuje
    na `scooters`, a nie na tabelę o zmienionej nazwie.
    """
    from app.db_models import ScooterRow  # import tutaj: db_models importuje Base z tego modułu

    if engine.dialect.name != "sqlite":
        return
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        columns = {row[1] for row in cursor.execute("PRAGMA table_info(scooters)").fetchall()}
        if not columns or "reserved_until" in columns:
            return  # nowa baza albo już po migracji
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("PRAGMA legacy_alter_table=ON")
        cursor.execute("ALTER TABLE scooters RENAME TO scooters_before_lab7_upgrade")
        raw.commit()
        ScooterRow.__table__.create(bind=engine)
        copied = ", ".join(sorted(columns))
        cursor.execute(f"INSERT INTO scooters ({copied}) SELECT {copied} FROM scooters_before_lab7_upgrade")
        cursor.execute("DROP TABLE scooters_before_lab7_upgrade")
        raw.commit()
        cursor.execute("PRAGMA legacy_alter_table=OFF")
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        raw.close()


def make_database(url: str):
    """One engine per application, a new session per operation."""
    options = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=options)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)

