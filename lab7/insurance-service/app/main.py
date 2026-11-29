"""Insurance Service — ubezpieczenia wypożyczeń hulajnóg z kaucją.

Właściciel danych: ubezpieczenia (osoba ubezpieczająca, warunki skopiowane z polisy,
składka, kaucja i jej status).

LAB7 - przepływ:
1. POST /insurances: dane wypożyczenia pobierane z PAYMENT-SERVICE (płatność + hulajnoga),
   składka i kaucja z wyceny polisy w POLICY-SERVICE. Płatność musi być jeszcze `pending`.
2. PaymentCompleted (w tle): kaucja `awaiting_payment -> held`.
3. InspectionCompleted (w tle, z MAINTENANCE-SERVICE po zwrocie hulajnogi):
   kaucja `held -> returned` (hulajnoga sprawna) albo `held -> retained` (uszkodzona).
"""
import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from urllib.error import HTTPError, URLError

from fastapi import FastAPI, HTTPException, Request

from app.eureka import create_eureka_client
from app.events import (
    INSPECTION_QUEUE,
    INSPECTION_ROUTING_KEY,
    PAYMENT_QUEUE,
    PAYMENT_ROUTING_KEY,
    parse_inspection_completed,
    parse_payment_completed,
)
from app.messaging import BrokerUnavailableError, RabbitEventBroker
from app.models import DepositStatus, Insurance, InsuranceCreate, InsuranceDetails

SERVICE_NAME = "Insurance Service"
EUREKA_APP_NAME = "INSURANCE-SERVICE"
DEFAULT_PORT = 8103

# Nazwy logiczne zależności w Eurece.
PAYMENT_SERVICE = "PAYMENT-SERVICE"
POLICY_SERVICE = "POLICY-SERVICE"
DEPENDENCY_TIMEOUT_SECONDS = 3

logger = logging.getLogger(__name__)


class InsuranceStore:
    """Magazyn w pamięci procesu. Zapisują go żądania HTTP i wątki konsumentów, stąd blokada."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.insurances: dict[int, Insurance] = {}
        self.processed_events: set[str] = set()


def create_app(eureka_client=None, event_broker=None) -> FastAPI:
    """Fabryka aplikacji. Testy podają zamiennik klienta Eureka i brokera."""
    registry = eureka_client if eureka_client is not None else create_eureka_client(
        EUREKA_APP_NAME, DEFAULT_PORT
    )
    broker = event_broker if event_broker is not None else RabbitEventBroker()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.store = InsuranceStore()
        app.state.eureka_client = registry
        app.state.event_broker = broker
        consumers = (
            (PAYMENT_QUEUE, PAYMENT_ROUTING_KEY, _handle_payment_event),
            (INSPECTION_QUEUE, INSPECTION_ROUTING_KEY, _handle_inspection_event),
        )
        for queue, routing_key, handler in consumers:
            if os.getenv("EVENT_CONSUMER", "background") == "background":
                broker.start_consumer(queue, routing_key, lambda event, h=handler: h(app.state.store, event))
            else:
                try:
                    broker.bind_queue(queue, routing_key)
                except BrokerUnavailableError:
                    logger.warning("RabbitMQ unavailable at startup; queue %s not bound yet", queue)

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
        description="Student microservice: rental insurance with a refundable deposit",
        version="0.7.0",
        lifespan=lifespan,
    )

    # ------------------------------------------------------------------ health

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": SERVICE_NAME}

    # ------------------------------------------------------------ insurances

    @app.get("/insurances", response_model=list[Insurance])
    async def list_insurances(
        request: Request,
        scooter_id: int | None = None,
        payment_id: int | None = None,
        deposit_status: DepositStatus | None = None,
    ) -> list[Insurance]:
        items = sorted(request.app.state.store.insurances.values(), key=lambda i: i.id)
        if scooter_id is not None:
            items = [i for i in items if i.scooter_id == scooter_id]
        if payment_id is not None:
            items = [i for i in items if i.payment_id == payment_id]
        if deposit_status is not None:
            items = [i for i in items if i.deposit_status == deposit_status]
        return items

    @app.get("/insurances/{insurance_id}", response_model=Insurance)
    async def get_insurance(insurance_id: int, request: Request) -> Insurance:
        return _get_or_404(request, insurance_id)

    @app.post("/insurances", response_model=Insurance, status_code=201)
    async def create_insurance(data: InsuranceCreate, request: Request) -> Insurance:
        store: InsuranceStore = request.app.state.store
        if data.id in store.insurances:
            raise HTTPException(status_code=409, detail="Insurance with this ID already exists")

        # 1. Wypożyczenie: płatność i hulajnoga z PAYMENT-SERVICE (jedno wywołanie).
        details = await _call_service(
            request, PAYMENT_SERVICE, f"/payments/{data.payment_id}/details", "Payment Service"
        )
        payment, scooter = _validate_payment_details(details, data.payment_id)
        if payment["status"] != "pending":
            raise HTTPException(status_code=409, detail="Payment is already paid")

        # 2. Warunki: składka i kaucja dla kategorii hulajnogi z POLICY-SERVICE.
        quote = await _call_service(
            request,
            POLICY_SERVICE,
            f"/policies/{data.policy_id}/quote?category={scooter['category']}&amount={payment['amount']}",
            "Policy Service",
        )
        if not isinstance(quote, dict) or not {"premium", "deposit", "policy_name", "rate_percent"} <= set(quote):
            raise HTTPException(status_code=502, detail="Policy Service returned an invalid response")

        insurance = Insurance(
            id=data.id,
            payment_id=data.payment_id,
            scooter_id=payment["scooter_id"],
            category=scooter["category"],
            policy_id=data.policy_id,
            policy_name=quote["policy_name"],
            provider=quote.get("provider", ""),
            rate_percent=quote["rate_percent"],
            rental_amount=payment["amount"],
            premium=quote["premium"],
            deposit_amount=quote["deposit"],
            total_due=round(payment["amount"] + quote["premium"] + quote["deposit"], 2),
            insured=data.insured,
        )
        # Sprawdzenia powtórzone pod blokadą: między wywołaniami sieciowymi mogło przyjść
        # równoległe żądanie z tym samym id albo dla tej samej płatności.
        with store.lock:
            if data.id in store.insurances:
                raise HTTPException(status_code=409, detail="Insurance with this ID already exists")
            if any(i.payment_id == data.payment_id and i.status == "active" for i in store.insurances.values()):
                raise HTTPException(status_code=409, detail="Payment is already insured")
            store.insurances[insurance.id] = insurance
        return insurance

    @app.post("/insurances/{insurance_id}/cancel", response_model=Insurance)
    async def cancel_insurance(insurance_id: int, request: Request) -> Insurance:
        """Anulować można tylko przed płatnością (kaucja jeszcze nie została pobrana)."""
        store: InsuranceStore = request.app.state.store
        with store.lock:
            insurance = _get_or_404(request, insurance_id)
            if insurance.status == "cancelled":
                raise HTTPException(status_code=409, detail="Insurance is already cancelled")
            if insurance.deposit_status != "awaiting_payment":
                raise HTTPException(status_code=409, detail="Insurance cannot be cancelled after payment")
            updated = insurance.model_copy(update={"status": "cancelled", "deposit_status": "cancelled"})
            store.insurances[insurance_id] = updated
        return updated

    @app.get("/insurances/{insurance_id}/details", response_model=InsuranceDetails)
    async def insurance_details(insurance_id: int, request: Request) -> InsuranceDetails:
        insurance = _get_or_404(request, insurance_id)
        details = await _call_service(
            request, PAYMENT_SERVICE, f"/payments/{insurance.payment_id}/details", "Payment Service"
        )
        payment, scooter = _validate_payment_details(details, insurance.payment_id)
        return InsuranceDetails(insurance=insurance, payment=payment, scooter=scooter)

    # ------------------------------------------- ręczna konsumpcja (diagnostyka)

    @app.post("/insurances/payment-events/consume")
    def consume_payment_events(request: Request) -> dict:
        return _consume(request, PAYMENT_QUEUE, _handle_payment_event)

    @app.post("/insurances/inspection-events/consume")
    def consume_inspection_events(request: Request) -> dict:
        return _consume(request, INSPECTION_QUEUE, _handle_inspection_event)

    return app


# --------------------------------------------------------------- konsumenci


def _handle_payment_event(store: InsuranceStore, event: dict) -> str:
    """PaymentCompleted -> kaucja `held`. Wyjątek z parsera -> DLQ; powrót -> ACK."""
    parsed = parse_payment_completed(event)
    if parsed is None:
        return "ignored"
    with store.lock:
        if parsed.event_id in store.processed_events:
            return "duplicates"
        store.processed_events.add(parsed.event_id)
        insurance = next(
            (i for i in store.insurances.values() if i.payment_id == parsed.payment_id and i.status == "active"),
            None,
        )
        if insurance is None:
            return "uninsured"  # wypożyczenie bez ubezpieczenia - zdarzenie nas nie dotyczy
        if insurance.deposit_status != "awaiting_payment":
            return "duplicates"  # inne zdarzenie o tej samej płatności: stan już zmieniony
        store.insurances[insurance.id] = insurance.model_copy(update={"deposit_status": "held"})
        return "applied"


def _handle_inspection_event(store: InsuranceStore, event: dict) -> str:
    """InspectionCompleted -> kaucja `returned` (ok) albo `retained` (damaged)."""
    parsed = parse_inspection_completed(event)
    if parsed is None:
        return "ignored"
    with store.lock:
        if parsed.event_id in store.processed_events:
            return "duplicates"
        store.processed_events.add(parsed.event_id)
        # Hulajnoga po zwrocie czeka na przegląd i nie da się jej wypożyczyć ponownie,
        # więc dla jednej hulajnogi jest najwyżej jedna kaucja `held`.
        held = [i for i in store.insurances.values() if i.scooter_id == parsed.scooter_id and i.deposit_status == "held"]
        if not held:
            return "unmatched"  # wypożyczenie bez ubezpieczenia albo kaucja już rozliczona
        insurance = max(held, key=lambda i: i.id)
        store.insurances[insurance.id] = insurance.model_copy(update={
            "deposit_status": "returned" if parsed.result == "ok" else "retained",
            "inspection_job_id": parsed.job_id,
            "inspection_result": parsed.result,
            "damage_description": parsed.damage_description,
        })
        return "applied"


def _consume(request: Request, queue: str, handler) -> dict:
    stats: dict[str, int] = {}

    def handle(event: dict) -> None:
        outcome = handler(request.app.state.store, event)
        stats[outcome] = stats.get(outcome, 0) + 1

    try:
        consumed = request.app.state.event_broker.consume_available(queue, handle)
    except BrokerUnavailableError as exc:
        raise HTTPException(status_code=503, detail="RabbitMQ broker is unavailable") from exc
    except (ValueError, LookupError) as exc:
        raise HTTPException(status_code=422, detail=f"Invalid event payload: {exc}") from exc
    return {"queue": queue, "consumed_messages": consumed, **stats}


# --------------------------------------------------------------- pomocnicze


def _get_or_404(request: Request, insurance_id: int) -> Insurance:
    insurance = request.app.state.store.insurances.get(insurance_id)
    if insurance is None:
        raise HTTPException(status_code=404, detail="Insurance not found")
    return insurance


def _error_detail(exc: HTTPError, default: str) -> str:
    try:
        detail = json.loads(exc.read().decode("utf-8")).get("detail")
    except Exception:  # noqa: BLE001 - treść błędu zależności jest tylko podpowiedzią
        return default
    return detail if isinstance(detail, str) else default


async def _call_service(request: Request, service: str, path: str, label: str):
    """Wywołanie innej usługi po nazwie logicznej w Eurece z mapowaniem błędów.

    404 i 409 zależności przekazujemy dalej (z jej opisem), inne błędy HTTP -> 502,
    brak połączenia lub timeout -> 503. HTTPError łapiemy przed URLError (podklasa).
    """
    try:
        return await request.app.state.eureka_client.do_service(
            service, path, return_type="json", timeout=DEPENDENCY_TIMEOUT_SECONDS
        )
    except HTTPError as exc:
        if exc.code in (404, 409):
            raise HTTPException(status_code=exc.code, detail=_error_detail(exc, f"{label} returned {exc.code}")) from exc
        raise HTTPException(status_code=502, detail=f"{label} returned an HTTP error") from exc
    except (URLError, TimeoutError) as exc:
        raise HTTPException(status_code=503, detail=f"{label} is unavailable") from exc


def _validate_payment_details(details, payment_id: int) -> tuple[dict, dict]:
    payment = details.get("payment") if isinstance(details, dict) else None
    scooter = details.get("scooter") if isinstance(details, dict) else None
    if (
        not isinstance(payment, dict)
        or not isinstance(scooter, dict)
        or payment.get("id") != payment_id
        or scooter.get("category") not in ("S", "A", "B", "C")
    ):
        raise HTTPException(status_code=502, detail="Payment Service returned an invalid response")
    return payment, scooter


app = create_app()
