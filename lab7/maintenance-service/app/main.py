"""Maintenance Service — mikrousługa serwisowania hulajnóg.

Właściciel danych: zlecenia serwisowe (`id`, `scooter_id`, `type`, `description`, `status`).
Danych hulajnóg NIE przechowuje - pyta o nie i zmienia ich stan przez SCOOTER-SERVICE (Eureka).

Maszyna stanów zlecenia:
  pending  →  in_progress  →  completed

LAB7:
- ScooterReturned (w tle) → zlecenie przeglądu (type=inspection).
- Zakończenie przeglądu z wynikiem ok/damaged:
    1. POST /scooters/{id}/inspection-result w SCOOTER-SERVICE (available albo maintenance),
    2. publikacja InspectionCompleted (INSURANCE-SERVICE rozlicza kaucję),
    3. jeśli hulajnoga trafiła do maintenance - automatyczne zlecenie serwisu.
- Zakończenie serwisu/naprawy: POST /scooters/{id}/service-complete (available, licznik = 0).
Każdy krok jest zapisywany na zleceniu, więc ponowienie po błędzie (503) nie powtarza
kroków już wykonanych.
"""
import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from urllib.error import HTTPError, URLError

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.eureka import create_eureka_client
from app.events import (
    INSPECTION_ROUTING_KEY,
    RETURNED_QUEUE,
    RETURNED_ROUTING_KEY,
    build_inspection_completed,
    parse_scooter_returned,
)
from app.messaging import BrokerUnavailableError, RabbitEventBroker
from app.models import (
    JobType,
    MaintenanceComplete,
    MaintenanceCreate,
    MaintenanceDetails,
    MaintenanceJob,
    MaintenanceStatus,
)

SERVICE_NAME = "Maintenance Service"
EUREKA_APP_NAME = "MAINTENANCE-SERVICE"
DEFAULT_PORT = 8104

SCOOTER_SERVICE = "SCOOTER-SERVICE"
DEPENDENCY_TIMEOUT_SECONDS = 3

logger = logging.getLogger(__name__)


class JobStore:
    """Magazyn w pamięci procesu. Zapisują go żądania HTTP i wątek konsumenta, stąd blokada."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: dict[int, MaintenanceJob] = {}
        self.processed_events: set[str] = set()
        # Zlecenia z przeglądu, które czekają na publikację InspectionCompleted po błędzie brokera.
        self.published_inspections: set[int] = set()

    def next_id(self) -> int:
        return max(self.jobs, default=0) + 1


def create_app(eureka_client=None, event_broker=None) -> FastAPI:
    """Fabryka aplikacji. Testy podają zamiennik klienta Eureka i brokera."""
    registry = eureka_client if eureka_client is not None else create_eureka_client(
        EUREKA_APP_NAME, DEFAULT_PORT
    )
    broker = event_broker if event_broker is not None else RabbitEventBroker()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.store = JobStore()
        app.state.eureka_client = registry
        app.state.event_broker = broker
        if os.getenv("EVENT_CONSUMER", "background") == "background":
            broker.start_consumer(
                RETURNED_QUEUE, RETURNED_ROUTING_KEY, lambda event: _handle_scooter_returned(app.state.store, event)
            )
        else:
            try:
                broker.bind_queue(RETURNED_QUEUE, RETURNED_ROUTING_KEY)
            except BrokerUnavailableError:
                logger.warning("RabbitMQ unavailable at startup; queue %s not bound yet", RETURNED_QUEUE)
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
        description="Student microservice for scooter maintenance management",
        version="0.7.0",
        lifespan=lifespan,
    )

    # ------------------------------------------------------------------ health

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": SERVICE_NAME}

    # -------------------------------------------------------------------- jobs

    @app.get("/jobs", response_model=list[MaintenanceJob])
    async def list_jobs(
        request: Request,
        type: JobType | None = None,
        status: MaintenanceStatus | None = None,
        scooter_id: int | None = None,
    ) -> list[MaintenanceJob]:
        jobs = sorted(request.app.state.store.jobs.values(), key=lambda j: j.id)
        if type is not None:
            jobs = [j for j in jobs if j.type == type]
        if status is not None:
            jobs = [j for j in jobs if j.status == status]
        if scooter_id is not None:
            jobs = [j for j in jobs if j.scooter_id == scooter_id]
        return jobs

    @app.get("/jobs/{job_id}", response_model=MaintenanceJob)
    async def get_job(job_id: int, request: Request) -> MaintenanceJob:
        return _get_or_404(request, job_id)

    @app.post("/jobs", response_model=MaintenanceJob, status_code=201)
    async def create_job(data: MaintenanceCreate, request: Request) -> MaintenanceJob:
        store: JobStore = request.app.state.store
        if data.id in store.jobs:
            raise HTTPException(status_code=409, detail="Job with this ID already exists")

        # Zlecenie powstaje tylko dla hulajnogi, której istnienie potwierdziła usługa floty.
        await _call_scooter(request, f"/scooters/{data.scooter_id}", expected_id=data.scooter_id)

        job = MaintenanceJob(**data.model_dump())
        with store.lock:
            if data.id in store.jobs:
                raise HTTPException(status_code=409, detail="Job with this ID already exists")
            store.jobs[job.id] = job
        return job

    @app.post("/jobs/{job_id}/start", response_model=MaintenanceJob)
    async def start_job(job_id: int, request: Request) -> MaintenanceJob:
        """Reguła: można rozpocząć tylko zlecenie w stanie `pending`."""
        store: JobStore = request.app.state.store
        with store.lock:
            job = _get_or_404(request, job_id)
            if job.status != "pending":
                raise HTTPException(
                    status_code=409,
                    detail=f"Job cannot be started from status '{job.status}' (must be 'pending')",
                )
            updated = job.model_copy(update={"status": "in_progress"})
            store.jobs[job_id] = updated
        return updated

    @app.post("/jobs/{job_id}/complete", response_model=MaintenanceJob)
    async def complete_job(
        job_id: int, request: Request, data: MaintenanceComplete | None = None
    ) -> MaintenanceJob:
        """Reguła: można zakończyć tylko zlecenie w stanie `in_progress`.

        Przegląd wymaga wyniku `ok` albo `damaged`; przy `damaged` także opisu usterki.
        Serwis i naprawa nie mają ani wyniku, ani opisu usterki.
        """
        store: JobStore = request.app.state.store
        job = _get_or_404(request, job_id)
        if job.status != "in_progress":
            raise HTTPException(
                status_code=409,
                detail=f"Job cannot be completed from status '{job.status}' (must be 'in_progress')",
            )
        result = data.result if data is not None else None
        damage = (data.damage_description or "").strip() if data is not None else ""
        if job.type == "inspection":
            if result is None:
                raise HTTPException(status_code=422, detail="Inspection result is required ('ok' or 'damaged')")
            if result == "damaged" and len(damage) < 3:
                raise HTTPException(
                    status_code=422, detail="Damage description is required for a damaged scooter (min. 3 characters)"
                )
            if result == "ok" and damage:
                raise HTTPException(status_code=422, detail="Damage description is only allowed for a damaged scooter")
            if job.result is not None and job.result != result:
                raise HTTPException(status_code=409, detail=f"Inspection result already recorded as '{job.result}'")
            job = await _complete_inspection(request, job, result, damage or None)
        else:
            if result is not None or damage:
                raise HTTPException(status_code=422, detail="Only inspections have a result")
            job = await _complete_service(request, job)
        return job

    @app.get("/jobs/{job_id}/details", response_model=MaintenanceDetails)
    async def job_details(job_id: int, request: Request) -> MaintenanceDetails:
        job = _get_or_404(request, job_id)
        scooter = await _call_scooter(request, f"/scooters/{job.scooter_id}", expected_id=job.scooter_id)
        return MaintenanceDetails(job=job, scooter=scooter)

    @app.post("/jobs/scooter-events/consume")
    def consume_scooter_events(request: Request) -> dict:
        """Ręczne pobranie oczekujących zdarzeń (diagnostyka; zwykle robi to konsument w tle)."""
        stats: dict[str, int] = {}

        def handle(event: dict) -> None:
            outcome = _handle_scooter_returned(request.app.state.store, event)
            stats[outcome] = stats.get(outcome, 0) + 1

        try:
            consumed = request.app.state.event_broker.consume_available(RETURNED_QUEUE, handle)
        except BrokerUnavailableError as exc:
            raise HTTPException(status_code=503, detail="RabbitMQ broker is unavailable") from exc
        except (ValueError, LookupError) as exc:
            raise HTTPException(status_code=422, detail=f"Invalid event payload: {exc}") from exc
        return {"queue": RETURNED_QUEUE, "consumed_messages": consumed, **stats}

    return app


# ------------------------------------------------------------ logika zleceń


async def _complete_inspection(
    request: Request, job: MaintenanceJob, result: str, damage: str | None
) -> MaintenanceJob:
    store: JobStore = request.app.state.store
    # Krok 1: wynik przeglądu do floty (pomijany przy ponowieniu, jeśli już wykonany).
    if job.scooter_status_after is None:
        scooter = await _call_scooter(
            request, f"/scooters/{job.scooter_id}/inspection-result", method="POST", data={"result": result}
        )
        job = _save(store, job.model_copy(update={
            "result": result, "damage_description": damage, "scooter_status_after": scooter.get("status"),
        }))

    # Krok 2: zdarzenie dla ubezpieczeń (błąd brokera -> 503, zlecenie zostaje in_progress).
    if job.id not in store.published_inspections:
        event = build_inspection_completed(
            job.id, job.scooter_id, result, job.scooter_status_after, job.damage_description
        )
        try:
            await run_in_threadpool(request.app.state.event_broker.publish, INSPECTION_ROUTING_KEY, event)
        except BrokerUnavailableError as exc:
            raise HTTPException(status_code=503, detail="RabbitMQ broker is unavailable") from exc
        store.published_inspections.add(job.id)

    # Krok 3: zakończenie i ewentualny serwis (uszkodzenie albo serwis okresowy).
    with store.lock:
        completed = job.model_copy(update={"status": "completed"})
        store.jobs[job.id] = completed
        if job.scooter_status_after == "maintenance":
            if result == "damaged":
                description = f"Naprawa po przeglądzie #{job.id}: {job.damage_description}"
            else:
                description = f"Serwis okresowy (limit wypożyczeń od ostatniego serwisu) #{job.id}"
            follow_up = MaintenanceJob(
                id=store.next_id(), scooter_id=job.scooter_id, type="service",
                description=description[:500], follow_up_of=job.id,
            )
            store.jobs[follow_up.id] = follow_up
    return completed


async def _complete_service(request: Request, job: MaintenanceJob) -> MaintenanceJob:
    store: JobStore = request.app.state.store
    try:
        scooter = await _call_scooter(request, f"/scooters/{job.scooter_id}/service-complete", method="POST")
        status_after = scooter.get("status")
    except HTTPException as exc:
        # Hulajnoga nie jest w maintenance (np. drobna naprawa sprawnej hulajnogi):
        # zlecenie się kończy, stan floty zostaje bez zmian.
        if exc.status_code != 409:
            raise
        status_after = None
    return _save(store, job.model_copy(update={"status": "completed", "scooter_status_after": status_after}))


def _handle_scooter_returned(store: JobStore, event: dict) -> str:
    """ScooterReturned -> nowe zlecenie przeglądu. Wyjątek z parsera -> DLQ; powrót -> ACK."""
    parsed = parse_scooter_returned(event)
    if parsed is None:
        return "ignored"
    with store.lock:
        if parsed.event_id in store.processed_events:
            return "duplicates"
        store.processed_events.add(parsed.event_id)
        serial = f" (SN {parsed.serial_number})" if parsed.serial_number else ""
        job = MaintenanceJob(
            id=store.next_id(), scooter_id=parsed.scooter_id, type="inspection",
            description=f"Przegląd po zwrocie hulajnogi{serial}", source_event_id=parsed.event_id,
        )
        store.jobs[job.id] = job
    return "created"


# --------------------------------------------------------------- pomocnicze


def _save(store: JobStore, job: MaintenanceJob) -> MaintenanceJob:
    with store.lock:
        store.jobs[job.id] = job
    return job


def _get_or_404(request: Request, job_id: int) -> MaintenanceJob:
    job = request.app.state.store.jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Maintenance job not found")
    return job


def _error_detail(exc: HTTPError, default: str) -> str:
    try:
        detail = json.loads(exc.read().decode("utf-8")).get("detail")
    except Exception:  # noqa: BLE001
        return default
    return detail if isinstance(detail, str) else default


async def _call_scooter(request: Request, path: str, method: str = "GET", data: dict | None = None,
                        expected_id: int | None = None) -> dict:
    """Wywołanie SCOOTER-SERVICE po nazwie logicznej w Eurece z mapowaniem błędów.

    404 -> 404, 409 (reguła floty) -> 409 z opisem floty, inny błąd HTTP -> 502,
    brak połączenia lub timeout -> 503.
    """
    kwargs = {"return_type": "json", "timeout": DEPENDENCY_TIMEOUT_SECONDS}
    if method != "GET":
        kwargs.update(method=method, headers={"Content-Type": "application/json"}, data=data)
    try:
        scooter = await request.app.state.eureka_client.do_service(SCOOTER_SERVICE, path, **kwargs)
    except HTTPError as exc:
        if exc.code == 404:
            raise HTTPException(status_code=404, detail="Scooter not found") from exc
        if exc.code == 409:
            raise HTTPException(status_code=409, detail=_error_detail(exc, "Scooter Service rejected the change")) from exc
        raise HTTPException(status_code=502, detail="Scooter Service returned an HTTP error") from exc
    except (URLError, TimeoutError) as exc:
        raise HTTPException(status_code=503, detail="Scooter Service is unavailable") from exc

    if not isinstance(scooter, dict) or (expected_id is not None and scooter.get("id") != expected_id):
        raise HTTPException(status_code=502, detail="Scooter Service returned an invalid response")
    return scooter


app = create_app()
