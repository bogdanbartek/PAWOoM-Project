import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.cache import JsonCache, make_redis
from app.database import Base, make_database, upgrade_schema
from app.db_models import ScooterRow  # noqa: F401 - rejestruje tabelę w Base.metadata
from app.eureka import create_eureka_client
from app.events import (
    QUEUE_NAME,
    RETURNED_ROUTING_KEY,
    ROUTING_KEY,
    PaymentEventRepository,
    build_scooter_returned,
    parse_payment_completed,
)
from app.messaging import BrokerUnavailableError, RabbitEventBroker
from app.models import (
    InspectionResultIn,
    PaymentSummary,
    ReleaseIn,
    ReservationIn,
    Scooter,
    ScooterCategory,
    ScooterCreate,
    ScooterUpdate,
    ScooterStatus,
)
from app.repository import (
    DuplicateScooterError,
    ScooterNotFoundError,
    ScooterRepository,
    ScooterStateError,
)

SERVICE_NAME = "Scooter Rental Service"
DEFAULT_DATABASE_URL = "sqlite:///./app.db"
DEFAULT_REDIS_URL = "redis://localhost:6379/0"
DEFAULT_CACHE_TTL_SECONDS = 60
EUREKA_APP_NAME = "SCOOTER-SERVICE"  # nazwa logiczna w Eurece (LAB3)
DEFAULT_PORT = 8101
# LAB7: serwis okresowy - po tylu wypożyczeniach hulajnoga po przeglądzie idzie do serwisu.
DEFAULT_SERVICE_INTERVAL_RENTALS = 3
# LAB7: długość doby wypożyczenia w sekundach (termin zwrotu = start + dni × doba).
DEFAULT_RENTAL_DAY_SECONDS = 86400

# Flota startowa dla świeżego wdrożenia (SEED_DEMO_FLEET=true i pusta tabela).
DEMO_FLEET = (
    ScooterCreate(id=1, serial_number="SEG-MAX-G2-0001", name="Hulajnoga 1", model="Segway Max G2", category="S"),
    ScooterCreate(id=2, serial_number="XMI-4PRO-0002", name="Hulajnoga 2", model="Xiaomi 4 Pro", category="A"),
    ScooterCreate(id=3, serial_number="XMI-4PRO-0003", name="Hulajnoga 3", model="Xiaomi 4 Pro", category="A"),
    ScooterCreate(id=4, serial_number="SEG-F40-0004", name="Hulajnoga 4", model="Segway F40", category="B"),
    ScooterCreate(id=5, serial_number="MTS-CITY-0005", name="Hulajnoga 5", model="Motus City", category="C"),
)

logger = logging.getLogger(__name__)


def create_app(
    database_url: str | None = None, redis_client=None, eureka_client=None, event_broker=None
) -> FastAPI:
    """Fabryka aplikacji.

    Parametry pozwalają testom podać bazę w `tmp_path`, zamiennik Redis
    i zamiennik klienta Eureka. Bez parametrów konfiguracja pochodzi ze
    zmiennych środowiskowych.
    """
    registry = eureka_client if eureka_client is not None else create_eureka_client(
        EUREKA_APP_NAME, DEFAULT_PORT
    )
    # LAB5: domyślnie RabbitMQ (RABBITMQ_URL), w testach InMemoryEventBroker.
    broker = event_broker if event_broker is not None else RabbitEventBroker()

    @asynccontextmanager
    async def storage_lifespan(app: FastAPI):
        # CACHE_PREFIX musi być ustawiony przed startem - bez niego nie wiadomo,
        # do kogo należą klucze na (potencjalnie wspólnym) serwerze Redis.
        prefix = os.environ.get("CACHE_PREFIX")
        if not prefix:
            raise RuntimeError("CACHE_PREFIX environment variable must be set before start")
        ttl = int(os.getenv("CACHE_TTL_SECONDS", str(DEFAULT_CACHE_TTL_SECONDS)))

        url = database_url or os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)
        engine, sessions = make_database(url)
        # LAB7: baza z wcześniejszej wersji dostaje nowe kolumny i status `reserved` (bez utraty danych).
        upgrade_schema(engine)
        # create_all tworzy brakujące tabele, nie kasuje danych i nie migruje kolumn.
        Base.metadata.create_all(engine)

        client = redis_client if redis_client is not None else make_redis(
            os.getenv("REDIS_URL", DEFAULT_REDIS_URL)
        )

        app.state.engine = engine
        app.state.redis = client
        interval = int(os.getenv("SERVICE_INTERVAL_RENTALS", str(DEFAULT_SERVICE_INTERVAL_RENTALS)))
        day_seconds = int(os.getenv("RENTAL_DAY_SECONDS", str(DEFAULT_RENTAL_DAY_SECONDS)))
        app.state.repository = ScooterRepository(sessions, service_interval=interval, day_seconds=day_seconds)
        if os.getenv("SEED_DEMO_FLEET", "false").lower() == "true" and not app.state.repository.list_all():
            for scooter in DEMO_FLEET:
                app.state.repository.create(scooter)
        app.state.cache = JsonCache(client, prefix=prefix, ttl=ttl, resource_name="scooter")
        # LAB5: osobny klucz dla podsumowania płatności (unieważniany przez konsumenta).
        app.state.payment_events = PaymentEventRepository(sessions, app.state.repository)
        app.state.summary_cache = JsonCache(
            client, prefix=prefix, ttl=ttl, resource_name="scooter-payment-summary"
        )
        try:
            yield
        finally:
            client.close()
            engine.dispose()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Kolejność: zasoby LAB2 -> start klienta Eureka -> żądania
        # -> stop klienta (wyrejestrowanie) -> zamknięcie zasobów LAB2.
        async with storage_lifespan(app):
            app.state.event_broker = broker
            if os.getenv("EVENT_CONSUMER", "background") == "background":
                # LAB7: konsument w tle sam deklaruje kolejkę i powiązanie, a przy braku
                # RabbitMQ ponawia próbę co kilka sekund (start HTTP od brokera nie zależy).
                broker.start_consumer(QUEUE_NAME, ROUTING_KEY, lambda event: _handle_payment_event(app, event))
            else:
                try:
                    broker.bind_queue(QUEUE_NAME, ROUTING_KEY)
                except BrokerUnavailableError:
                    logger.warning("RabbitMQ unavailable at startup; queue %s not bound yet", QUEUE_NAME)
            app.state.eureka_client = registry
            await registry.start()
            try:
                yield
            finally:
                try:
                    await registry.stop()
                finally:
                    broker.close()

    app = FastAPI(
        title=SERVICE_NAME,
        description="Student microservice for scooter rentals",
        version="0.7.0",
        lifespan=lifespan,
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": SERVICE_NAME}

    @app.get("/ready")
    def ready(request: Request):
        """Rozszerzenie LAB2: gotowość zależności (baza wymagana, cache opcjonalny)."""
        try:
            with request.app.state.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except SQLAlchemyError:
            return JSONResponse(
                status_code=503,
                content={"status": "error", "service": SERVICE_NAME, "database": "down", "cache": "unknown"},
            )
        try:
            request.app.state.redis.ping()
            cache_state = "up"
        except RedisError:
            cache_state = "down"
        return {
            "status": "ok" if cache_state == "up" else "degraded",
            "service": SERVICE_NAME,
            "database": "up",
            "cache": cache_state,
        }

    @app.get("/scooters", response_model=list[Scooter])
    def list_scooters(
        request: Request, status: ScooterStatus | None = None, category: ScooterCategory | None = None
    ) -> list[Scooter]:
        """LAB7: opcjonalne filtry, np. ?status=available&category=A (lista dla klienta)."""
        _expire_reservations(request)
        return request.app.state.repository.list_all(status=status, category=category)

    @app.get("/scooters/by-serial/{serial_number}", response_model=Scooter)
    def get_scooter_by_serial(serial_number: str, request: Request) -> Scooter:
        """LAB7: identyfikacja hulajnogi po numerze seryjnym (np. z naklejki na ramie)."""
        try:
            return request.app.state.repository.get_by_serial(serial_number)
        except ScooterNotFoundError:
            raise HTTPException(status_code=404, detail="Scooter not found")

    @app.get("/scooters/{scooter_id}", response_model=Scooter)
    def get_scooter(scooter_id: int, request: Request, response: Response) -> Scooter:
        """Cache-aside: najpierw Redis, przy MISS baza i zapis kopii z TTL."""
        cache: JsonCache = request.app.state.cache
        cached, source = cache.get(scooter_id)
        if cached is not None and not _reservation_expired(request, cached):
            response.headers["X-Cache"] = source  # HIT
            return Scooter.model_validate(cached)
        if cached is not None:
            source = "MISS"  # kopia pokazuje rezerwację, która już wygasła - czytamy z bazy

        _expire_reservations(request)
        try:
            scooter = request.app.state.repository.get(scooter_id)
        except ScooterNotFoundError:
            # Odpowiedzi 404 nie zapisujemy w cache.
            raise HTTPException(status_code=404, detail="Scooter not found")

        if source != "BYPASS" and not cache.put(scooter_id, scooter.model_dump(mode="json")):
            source = "BYPASS"  # Redis padł między GET a SET
        response.headers["X-Cache"] = source
        return scooter

    @app.get("/scooters/{scooter_id}/payment-summary", response_model=PaymentSummary)
    def get_payment_summary(scooter_id: int, request: Request, response: Response) -> PaymentSummary:
        """LAB5: stan aktualizowany przez zdarzenia PaymentCompleted; cache-aside jak w LAB2."""
        cache: JsonCache = request.app.state.summary_cache
        cached, source = cache.get(scooter_id)
        if cached is not None:
            response.headers["X-Cache"] = source  # HIT
            return PaymentSummary.model_validate(cached)
        try:
            summary = request.app.state.payment_events.summary(scooter_id)
        except ScooterNotFoundError:
            raise HTTPException(status_code=404, detail="Scooter not found")
        if source != "BYPASS" and not cache.put(scooter_id, summary.model_dump(mode="json")):
            source = "BYPASS"
        response.headers["X-Cache"] = source
        return summary

    @app.post("/scooters/payment-events/consume")
    def consume_payment_events(request: Request) -> dict:
        """Ręczne pobranie oczekujących wiadomości (diagnostyka; zwykle robi to konsument w tle)."""
        stats = {"applied": 0, "duplicates": 0, "ignored": 0}

        def handle_event(event: dict) -> None:
            stats[_handle_payment_event(request.app, event)] += 1

        try:
            consumed = request.app.state.event_broker.consume_available(QUEUE_NAME, handle_event)
        except BrokerUnavailableError as exc:
            raise HTTPException(status_code=503, detail="RabbitMQ broker is unavailable") from exc
        except (ValueError, LookupError) as exc:
            # InvalidEventError, nieznana hulajnoga, niepoprawny JSON: wiadomość trafiła
            # do kolejki martwych wiadomości pawoom.dead-letter (basic_nack, requeue=False).
            raise HTTPException(status_code=422, detail=f"Invalid event payload: {exc}") from exc
        return {
            "queue": QUEUE_NAME,
            "consumed_messages": consumed,
            "applied_events": stats["applied"],
            "duplicate_events": stats["duplicates"],
            "ignored_events": stats["ignored"],
            "unique_events_processed": request.app.state.payment_events.processed_count(),
        }

    @app.post("/scooters", response_model=Scooter, status_code=201)
    def create_scooter(data: ScooterCreate, request: Request) -> Scooter:
        try:
            return request.app.state.repository.create(data)
        except DuplicateScooterError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.put("/scooters/{scooter_id}", response_model=Scooter)
    def update_scooter(scooter_id: int, data: ScooterUpdate, request: Request) -> Scooter:
        try:
            scooter = request.app.state.repository.update(scooter_id, data)
        except ScooterNotFoundError:
            raise HTTPException(status_code=404, detail="Scooter not found")
        except DuplicateScooterError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except ScooterStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        if not request.app.state.cache.delete(scooter_id):
            logger.warning("Cache invalidation failed for scooter %s", scooter_id)
        return scooter

    @app.delete("/scooters/{scooter_id}", status_code=204)
    def delete_scooter(scooter_id: int, request: Request) -> Response:
        try:
            request.app.state.repository.delete(scooter_id)
        except ScooterNotFoundError:
            raise HTTPException(status_code=404, detail="Scooter not found")
        except ScooterStateError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        if not request.app.state.cache.delete(scooter_id):
            logger.warning("Cache invalidation failed for scooter %s", scooter_id)
        return Response(status_code=204)

    @app.post("/scooters/{scooter_id}/reserve", response_model=Scooter)
    def reserve_scooter(scooter_id: int, data: ReservationIn, request: Request) -> Scooter:
        """LAB7: rezerwacja dla płatności (PAYMENT-SERVICE). Druga płatność za tę hulajnogę -> 409."""
        return _change_status(
            request, scooter_id,
            lambda sid: request.app.state.repository.reserve(sid, data.payment_id, data.minutes),
        )

    @app.post("/scooters/{scooter_id}/release", response_model=Scooter)
    def release_scooter(scooter_id: int, data: ReleaseIn, request: Request) -> Scooter:
        """LAB7: zwolnienie rezerwacji po anulowaniu płatności."""
        return _change_status(
            request, scooter_id, lambda sid: request.app.state.repository.release(sid, data.payment_id)
        )

    @app.post("/scooters/{scooter_id}/rent", response_model=Scooter)
    def rent_scooter(scooter_id: int, request: Request) -> Scooter:
        """Ręczne wydanie przez obsługę. Klient wypożycza przez płatność (PaymentCompleted)."""
        return _change_status(request, scooter_id, request.app.state.repository.rent)

    @app.post("/scooters/{scooter_id}/return", response_model=Scooter)
    def return_scooter(scooter_id: int, request: Request) -> Scooter:
        """LAB7: rented -> inspection i zdarzenie ScooterReturned (publikacja przed commitem)."""

        def publish_returned(scooter: Scooter, info) -> None:
            request.app.state.event_broker.publish(RETURNED_ROUTING_KEY, build_scooter_returned(scooter, info))

        def operation(sid: int) -> Scooter:
            return request.app.state.repository.return_scooter(sid, publish_returned)

        try:
            return _change_status(request, scooter_id, operation)
        except BrokerUnavailableError as exc:
            # Wyjątek z publikacji wycofał transakcję: hulajnoga nadal `rented`, klient może ponowić.
            raise HTTPException(status_code=503, detail="RabbitMQ broker is unavailable") from exc

    @app.post("/scooters/{scooter_id}/inspection-result", response_model=Scooter)
    def inspection_result(scooter_id: int, data: InspectionResultIn, request: Request) -> Scooter:
        """LAB7: wynik przeglądu z MAINTENANCE-SERVICE: inspection -> available / maintenance."""
        return _change_status(
            request, scooter_id,
            lambda sid: request.app.state.repository.apply_inspection_result(sid, data.result),
        )

    @app.post("/scooters/{scooter_id}/service-complete", response_model=Scooter)
    def service_complete(scooter_id: int, request: Request) -> Scooter:
        """LAB7: koniec serwisu z MAINTENANCE-SERVICE: maintenance -> available, licznik = 0."""
        return _change_status(request, scooter_id, request.app.state.repository.complete_service)

    return app


def _handle_payment_event(app: FastAPI, event: dict) -> str:
    """Skutek jednego zdarzenia PaymentCompleted; wspólny dla konsumenta w tle i /consume.

    Wyjątek (zła treść, nieznana hulajnoga) -> basic_nack bez ponowienia (DLQ).
    Powrót bez wyjątku -> basic_ack (po commicie w SQLite).
    """
    parsed = parse_payment_completed(event)
    if parsed is None:
        return "ignored"
    rental = app.state.payment_events.apply_payment_completed(parsed)  # commit w SQLite
    if rental is None:
        return "duplicates"
    if rental == "conflict":
        logger.warning("Payment %s completed, but scooter %s was not reserved for it",
                       parsed.payment_id, parsed.scooter_id)
    # Dopiero po commicie unieważniamy kopie - kolejny GET przez bramkę da MISS.
    for cache, key in ((app.state.summary_cache, parsed.scooter_id), (app.state.cache, parsed.scooter_id)):
        if not cache.delete(key):
            logger.warning("Cache invalidation failed for scooter %s", key)
    return "applied"


def _reservation_expired(request: Request, cached: dict) -> bool:
    until = cached.get("reserved_until")
    if cached.get("status") != "reserved" or not isinstance(until, str):
        return False
    return until < request.app.state.repository.clock().isoformat(timespec="seconds")


def _expire_reservations(request: Request) -> None:
    for scooter_id in request.app.state.repository.expire_reservations():
        if not request.app.state.cache.delete(scooter_id):
            logger.warning("Cache invalidation failed for scooter %s", scooter_id)


def _change_status(request: Request, scooter_id: int, operation) -> Scooter:
    try:
        scooter = operation(scooter_id)  # commit w bazie
    except ScooterNotFoundError:
        raise HTTPException(status_code=404, detail="Scooter not found")
    except ScooterStateError as exc:
        # Reguła odrzuciła operację: transakcja wycofana, cache nietknięty.
        raise HTTPException(status_code=409, detail=str(exc))

    # Dopiero PO commicie unieważniamy kopię w cache. Błąd Redis nie cofa zapisu
    # w bazie - stara wartość może wtedy przetrwać najdłużej do końca TTL.
    if not request.app.state.cache.delete(scooter_id):
        logger.warning("Cache invalidation failed for scooter %s", scooter_id)
    return scooter


app = create_app()
