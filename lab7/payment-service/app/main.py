"""Payment Service (LAB3) - druga usługa systemu wypożyczalni hulajnóg.

Właściciel danych: płatności i cennik. Danych hulajnóg NIE przechowuje - pyta o nie
SCOOTER-SERVICE przez Eurekę.

LAB7 (sens biznesowy):
1. POST /payments rezerwuje hulajnogę we flocie (POST /scooters/{id}/reserve) - druga płatność
   za tę samą hulajnogę dostaje 409 od razu, a nie dopiero po zapłacie.
2. INSURANCE-SERVICE dopisuje składkę i kaucję (POST /payments/{id}/insurance).
3. POST /payments/{id}/pay pobiera całą kwotę (wypożyczenie + składka + kaucja) i publikuje
   PaymentCompleted - flota sama zmienia rezerwację w wypożyczenie.
4. DepositSettled (w tle, z INSURANCE-SERVICE po przeglądzie) zamyka płatność: zwrot kaucji,
   potrącenia i ewentualna dopłata klienta.
Dane leżą w SQLite (storage.py), więc restart usługi ich nie gubi.
"""
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError

from fastapi import FastAPI, HTTPException, Request

from app.eureka import create_eureka_client
from app.events import (
    COMPLETED_EVENT_TYPE,
    COMPLETED_ROUTING_KEY,
    DEPOSIT_QUEUE,
    DEPOSIT_ROUTING_KEY,
    InvalidEventError,
    parse_deposit_settled,
)
from app.messaging import BrokerUnavailableError, RabbitEventBroker
from app.models import InsuranceCharges, Payment, PaymentCreate, PaymentDetails, Pricing, PricingEntry
from app.pricing import DAILY_RATES, UnknownCategoryError, daily_rate, quote
from app.storage import Database, KeySet, Table

SERVICE_NAME = "Payment Service"
EUREKA_APP_NAME = "PAYMENT-SERVICE"
DEFAULT_PORT = 8102

SCOOTER_SERVICE = "SCOOTER-SERVICE"  # nazwa logiczna zależności w Eurece
DEPENDENCY_TIMEOUT_SECONDS = 3
# LAB7: tyle minut klient ma na zapłatę, zanim rezerwacja hulajnogi wygaśnie.
DEFAULT_RESERVATION_MINUTES = 15

# LAB5: kontrakt zdarzenia (exchange pawoom.events, typ topic - w messaging.py).
EVENT_TYPE = COMPLETED_EVENT_TYPE
ROUTING_KEY = COMPLETED_ROUTING_KEY

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class PaymentStore:
    """Płatności i przetworzone zdarzenia w SQLite. `lock` = blokada + transakcja."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.payments: Table[Payment] = Table(db, "payments", Payment)
        self.processed_events = KeySet(db, "processed_events")

    @property
    def lock(self):
        return self.db.transaction()


def create_app(eureka_client=None, event_broker=None, database_path: str | None = None) -> FastAPI:
    """Fabryka aplikacji. Testy podają zamiennik klienta Eureka i brokera (InMemoryEventBroker)."""
    registry = eureka_client if eureka_client is not None else create_eureka_client(
        EUREKA_APP_NAME, DEFAULT_PORT
    )
    broker = event_broker if event_broker is not None else RabbitEventBroker()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(database_path)
        app.state.store = PaymentStore(db)
        app.state.payments = app.state.store.payments  # zgodność z kodem i testami LAB3-LAB5
        app.state.clock = _now
        app.state.reservation_minutes = int(os.getenv("RESERVATION_MINUTES", str(DEFAULT_RESERVATION_MINUTES)))
        app.state.eureka_client = registry
        app.state.event_broker = broker
        # PaymentCompleted: producent nie deklaruje kolejek (robią to konsumenci).
        # DepositSettled: tu Payment jest konsumentem, więc sam deklaruje swoją kolejkę.
        if os.getenv("EVENT_CONSUMER", "background") == "background":
            broker.start_consumer(DEPOSIT_QUEUE, DEPOSIT_ROUTING_KEY, lambda event: _handle_deposit_settled(app, event))
        else:
            try:
                broker.bind_queue(DEPOSIT_QUEUE, DEPOSIT_ROUTING_KEY)
            except BrokerUnavailableError:
                logger.warning("RabbitMQ unavailable at startup; queue %s not bound yet", DEPOSIT_QUEUE)
        await registry.start()
        try:
            yield
        finally:
            try:
                await registry.stop()
            finally:
                broker.close()
                db.close()

    app = FastAPI(
        title=SERVICE_NAME,
        description="Student microservice for scooter rental payments",
        version="0.7.1",
        lifespan=lifespan,
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": SERVICE_NAME}

    @app.get("/payments/pricing", response_model=Pricing)
    async def pricing() -> Pricing:
        """LAB7: cennik (stawka dzienna wg kategorii). Trasa przed /payments/{payment_id}."""
        return Pricing(rates=[PricingEntry(category=c, daily_rate=r) for c, r in DAILY_RATES.items()])

    @app.get("/payments", response_model=list[Payment])
    async def list_payments(request: Request, scooter_id: int | None = None) -> list[Payment]:
        payments = request.app.state.payments.values()
        if scooter_id is not None:
            payments = [p for p in payments if p.scooter_id == scooter_id]
        return payments

    @app.get("/payments/{payment_id}", response_model=Payment)
    async def get_payment(payment_id: int, request: Request) -> Payment:
        return _get_or_404(request, payment_id)

    @app.post("/payments", response_model=Payment, status_code=201)
    async def create_payment(data: PaymentCreate, request: Request) -> Payment:
        payments = request.app.state.payments
        if data.id in payments:
            raise HTTPException(status_code=409, detail="Payment with this ID already exists")

        # LAB7: rezerwacja we flocie zamiast samego sprawdzenia statusu - jedna płatność na hulajnogę.
        scooter = await _call_scooter(
            request, data.scooter_id, f"/scooters/{data.scooter_id}/reserve",
            {"payment_id": data.id, "minutes": request.app.state.reservation_minutes},
        )
        # LAB7: kwota = dni × stawka dzienna kategorii hulajnogi.
        try:
            rate = daily_rate(scooter.get("category"))
        except UnknownCategoryError as exc:
            raise HTTPException(
                status_code=502, detail="Scooter Service returned an unknown category"
            ) from exc

        amount = quote(scooter["category"], data.rental_days)
        payment = Payment(
            **data.model_dump(),
            category=scooter["category"],
            daily_rate=rate,
            amount=amount,
            total_amount=amount,
            status="pending",
            reserved_until=scooter.get("reserved_until"),
        )
        with request.app.state.store.lock:
            if data.id in payments:
                raise HTTPException(status_code=409, detail="Payment with this ID already exists")
            payments[payment.id] = payment
        return payment

    @app.post("/payments/{payment_id}/insurance", response_model=Payment)
    def attach_insurance(payment_id: int, data: InsuranceCharges, request: Request) -> Payment:
        """LAB7: INSURANCE-SERVICE dopisuje składkę i kaucję. Jedno ubezpieczenie na płatność."""
        with request.app.state.store.lock:
            payment = _get_or_404(request, payment_id)
            if payment.status != "pending":
                raise HTTPException(status_code=409, detail=f"Payment is already {payment.status}")
            if payment.insurance_id is not None and payment.insurance_id != data.insurance_id:
                raise HTTPException(status_code=409, detail="Payment is already insured")
            updated = payment.model_copy(update={
                "insurance_id": data.insurance_id,
                "premium": round(data.premium, 2),
                "deposit": round(data.deposit, 2),
                "total_amount": round(payment.amount + data.premium + data.deposit, 2),
            })
            request.app.state.payments[payment_id] = updated
        return updated

    @app.delete("/payments/{payment_id}/insurance/{insurance_id}", response_model=Payment)
    def detach_insurance(payment_id: int, insurance_id: int, request: Request) -> Payment:
        """LAB7: anulowanie ubezpieczenia przed zapłatą usuwa składkę i kaucję z płatności."""
        with request.app.state.store.lock:
            payment = _get_or_404(request, payment_id)
            if payment.insurance_id != insurance_id:
                raise HTTPException(status_code=404, detail="Insurance is not attached to this payment")
            if payment.status != "pending":
                raise HTTPException(status_code=409, detail=f"Payment is already {payment.status}")
            updated = payment.model_copy(update={
                "insurance_id": None, "premium": 0.0, "deposit": 0.0, "total_amount": payment.amount,
            })
            request.app.state.payments[payment_id] = updated
        return updated

    @app.post("/payments/{payment_id}/pay", response_model=Payment)
    def pay(payment_id: int, request: Request) -> Payment:
        # Zwykłe `def`: publikacja przez pika jest blokująca, FastAPI uruchomi ją w puli wątków.
        store: PaymentStore = request.app.state.store
        with store.lock:
            payment = _get_or_404(request, payment_id)  # 404 -> brak publikacji
            if payment.status != "pending":  # reguła biznesowa, 409 -> brak publikacji
                raise HTTPException(status_code=409, detail=f"Payment is already {payment.status}")
            now = request.app.state.clock()
            if payment.reserved_until is not None and payment.reserved_until < now.isoformat(timespec="seconds"):
                store.payments[payment_id] = payment.model_copy(update={"status": "expired"})
                expired = True
            else:
                expired = False
        if expired:  # poza blokiem: wyjątek w bloku wycofałby zapis statusu `expired`
            raise HTTPException(status_code=409, detail="Reservation expired, create a new payment")
        if payment.insurance_id is None:
            raise HTTPException(status_code=409, detail="Rental requires an insurance with a deposit")

        with store.lock:
            paid = payment.model_copy(update={"status": "paid", "paid_at": now.isoformat(timespec="seconds")})
            event = {
                "event_id": f"evt-{uuid.uuid4().hex[:12]}",
                "event_type": EVENT_TYPE,
                "payment_id": paid.id,
                "scooter_id": paid.scooter_id,
                "amount": paid.amount,
                # LAB7: nowe pola (konsumenci z Tolerant Reader mogą je pominąć).
                "rental_days": paid.rental_days,
                "category": paid.category,
                "insurance_id": paid.insurance_id,
                "premium": paid.premium,
                "deposit": paid.deposit,
                "total_amount": paid.total_amount,
                "occurred_at": now.isoformat(),
            }
            try:
                request.app.state.event_broker.publish(ROUTING_KEY, event)
            except BrokerUnavailableError as exc:
                # Płatność zostaje `pending` - klient może ponowić. Nie ma "opłaconej" płatności bez zdarzenia.
                raise HTTPException(status_code=503, detail="RabbitMQ broker is unavailable") from exc
            # Zapis dopiero po udanej publikacji (jak PARCEL-SERVICE w pakiecie LAB5).
            store.payments[payment_id] = paid
        return paid

    @app.post("/payments/{payment_id}/cancel", response_model=Payment)
    async def cancel_payment(payment_id: int, request: Request) -> Payment:
        """LAB7: rezygnacja przed zapłatą zwalnia rezerwację hulajnogi.

        Najpierw trzeba anulować ubezpieczenie (ono wie o kaucji), potem płatność.
        """
        payment = _get_or_404(request, payment_id)
        if payment.status not in ("pending", "expired"):
            raise HTTPException(status_code=409, detail=f"Payment is already {payment.status}")
        if payment.insurance_id is not None:
            raise HTTPException(status_code=409, detail="Cancel the insurance first")
        try:
            await _call_scooter(
                request, payment.scooter_id, f"/scooters/{payment.scooter_id}/release", {"payment_id": payment.id}
            )
        except HTTPException as exc:
            if exc.status_code != 409:  # 409: rezerwacja już wygasła albo została przejęta - nic do zwolnienia
                raise
        with request.app.state.store.lock:
            current = _get_or_404(request, payment_id)
            if current.status not in ("pending", "expired") or current.insurance_id is not None:
                raise HTTPException(status_code=409, detail="Payment changed during cancellation")
            cancelled = current.model_copy(update={"status": "cancelled"})
            request.app.state.payments[payment_id] = cancelled
        return cancelled

    @app.get("/payments/{payment_id}/details", response_model=PaymentDetails)
    async def payment_details(payment_id: int, request: Request) -> PaymentDetails:
        payment = _get_or_404(request, payment_id)
        scooter = await _call_scooter(request, payment.scooter_id, f"/scooters/{payment.scooter_id}")
        return PaymentDetails(payment=payment, scooter=scooter)

    @app.post("/payments/deposit-events/consume")
    def consume_deposit_events(request: Request) -> dict:
        """Ręczne pobranie oczekujących DepositSettled (diagnostyka; zwykle robi to konsument w tle)."""
        stats: dict[str, int] = {}

        def handle(event: dict) -> None:
            outcome = _handle_deposit_settled(request.app, event)
            stats[outcome] = stats.get(outcome, 0) + 1

        try:
            consumed = request.app.state.event_broker.consume_available(DEPOSIT_QUEUE, handle)
        except BrokerUnavailableError as exc:
            raise HTTPException(status_code=503, detail="RabbitMQ broker is unavailable") from exc
        except (ValueError, LookupError) as exc:
            raise HTTPException(status_code=422, detail=f"Invalid event payload: {exc}") from exc
        return {"queue": DEPOSIT_QUEUE, "consumed_messages": consumed, **stats}

    return app


def _handle_deposit_settled(app: FastAPI, event: dict) -> str:
    """DepositSettled -> płatność `closed` ze zwrotem kaucji. Wyjątek z parsera -> DLQ; powrót -> ACK."""
    parsed = parse_deposit_settled(event)
    if parsed is None:
        return "ignored"
    store: PaymentStore = app.state.store
    with store.lock:
        if parsed.event_id in store.processed_events:
            return "duplicates"
        payment = store.payments.get(parsed.payment_id)
        if payment is None:
            raise LookupError(f"Payment {parsed.payment_id} not found")
        if payment.status == "closed":
            store.processed_events.add(parsed.event_id)
            return "duplicates"  # inne zdarzenie o tej samej płatności: już rozliczona
        if payment.status != "paid" or payment.insurance_id != parsed.insurance_id:
            raise InvalidEventError(f"Payment {payment.id} cannot be settled (status {payment.status})")
        store.payments[payment.id] = payment.model_copy(update={
            "status": "closed",
            "deposit_deducted": parsed.deposit_deducted,
            "deposit_refund": parsed.deposit_refund,
            "amount_due": parsed.amount_due,
            "settled_at": parsed.occurred_at or _now().isoformat(),
        })
        store.processed_events.add(parsed.event_id)
    return "applied"


def _get_or_404(request: Request, payment_id: int) -> Payment:
    payment = request.app.state.payments.get(payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")
    return payment


def _error_detail(exc: HTTPError, default: str) -> str:
    try:
        detail = json.loads(exc.read().decode("utf-8")).get("detail")
    except Exception:  # noqa: BLE001 - treść błędu zależności jest tylko podpowiedzią
        return default
    return detail if isinstance(detail, str) else default


async def _call_scooter(request: Request, scooter_id: int, path: str, data: dict | None = None) -> dict:
    """Wywołanie SCOOTER-SERVICE po nazwie logicznej w Eurece (GET, albo POST z `data`).

    404 -> 404, 409 (reguła floty, np. hulajnoga zajęta) -> 409 z opisem floty,
    inny błąd HTTP -> 502, brak połączenia lub timeout -> 503.
    HTTPError musi być łapany przed URLError (jest jego podklasą).
    """
    kwargs = {"return_type": "json", "timeout": DEPENDENCY_TIMEOUT_SECONDS}
    if data is not None:
        kwargs.update(method="POST", headers={"Content-Type": "application/json"}, data=data)
    try:
        scooter = await request.app.state.eureka_client.do_service(SCOOTER_SERVICE, path, **kwargs)
    except HTTPError as exc:
        if exc.code == 404:
            raise HTTPException(status_code=404, detail="Scooter not found") from exc
        if exc.code == 409:
            raise HTTPException(
                status_code=409, detail=_error_detail(exc, "Scooter is not available for rental")
            ) from exc
        raise HTTPException(
            status_code=502, detail="Scooter Service returned an HTTP error"
        ) from exc
    except (URLError, TimeoutError) as exc:
        raise HTTPException(status_code=503, detail="Scooter Service is unavailable") from exc

    # Odpowiedź niezgodna z kontraktem (np. nie JSON-obiekt hulajnogi) to też błąd zależności.
    if not isinstance(scooter, dict) or scooter.get("id") != scooter_id:
        raise HTTPException(status_code=502, detail="Scooter Service returned an invalid response")
    return scooter


app = create_app()
