"""Broker zdarzeń RabbitMQ i jego zamiennik w pamięci do testów.

Ten sam plik jest w każdej usłudze, która publikuje albo odbiera zdarzenia (cienki adapter
techniczny, bez modeli domenowych). Baza: pakiet LAB5 prowadzącego.

LAB7 (zmiany):
- `start_consumer`: konsument w tle (wątek z basic_consume) zamiast wyłącznie ręcznego `/consume`;
  sam łączy się ponownie, gdy RabbitMQ jest niedostępny albo zerwie połączenie.
- Kolejka martwych wiadomości `pawoom.dead-letter`: zdarzenie z błędną treścią dostaje
  basic_nack(requeue=False) i trafia tam, zamiast wracać na początek kolejki i blokować resztę.
- Każda kolejka konsumenta jest deklarowana w jednym miejscu (`_declare_queue`) z tymi samymi
  argumentami, bo RabbitMQ odrzuca ponowną deklarację z innymi (PRECONDITION_FAILED).
"""
from __future__ import annotations

import json
import logging
import os
import threading
from collections import deque
from typing import Any, Callable

EXCHANGE_NAME = "pawoom.events"
DEAD_LETTER_EXCHANGE = "pawoom.dead-letter"
DEAD_LETTER_QUEUE = "pawoom.dead-letter"
RECONNECT_DELAY_SECONDS = 5.0
PREFETCH_COUNT = 10

Handler = Callable[[dict[str, Any]], Any]

logger = logging.getLogger(__name__)


class BrokerUnavailableError(RuntimeError):
    """Raised when the message broker cannot be reached."""


def is_invalid_event_error(exc: BaseException) -> bool:
    """Błąd treści zdarzenia (do DLQ, 422), a nie awaria brokera ani usługi."""
    return isinstance(exc, (ValueError, LookupError))


class InMemoryEventBroker:
    """Deterministic in-memory message broker for isolated unit tests."""

    def __init__(self, down: bool = False) -> None:
        self.down = down
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.dead_letters: list[dict[str, Any]] = []
        self.consumers: dict[str, Handler] = {}
        self._queues: dict[str, deque[dict[str, Any]]] = {}
        self._bindings: dict[str, list[str]] = {}
        self.closed = False

    def bind_queue(self, queue_name: str, routing_key: str) -> None:
        self._queues.setdefault(queue_name, deque())
        queues = self._bindings.setdefault(routing_key, [])
        if queue_name not in queues:
            queues.append(queue_name)

    def start_consumer(self, queue_name: str, routing_key: str, handler: Handler) -> None:
        """Zapamiętuje handler; wiadomości dostarcza dopiero `drain()` (testy są deterministyczne)."""
        self.bind_queue(queue_name, routing_key)
        self.consumers[queue_name] = handler

    def drain(self) -> int:
        """Dostarcza wszystkie oczekujące wiadomości zarejestrowanym konsumentom (jak wątek w tle)."""
        delivered = 0
        for queue_name, handler in list(self.consumers.items()):
            while self._queues.get(queue_name):
                try:
                    delivered += self.consume_available(queue_name, handler, limit=1)
                except Exception as exc:  # noqa: BLE001 - jak w wątku: błąd nie zatrzymuje reszty
                    if not is_invalid_event_error(exc):
                        raise
        return delivered

    def queued(self, queue_name: str) -> int:
        return len(self._queues.get(queue_name, ()))

    def publish(self, routing_key: str, event: dict[str, Any]) -> None:
        if self.down:
            raise BrokerUnavailableError("RabbitMQ is unavailable")
        payload = json.loads(json.dumps(event))
        self.published.append((routing_key, payload))
        for queue_name in self._bindings.get(routing_key, []):
            self._queues.setdefault(queue_name, deque()).append(payload)

    def consume_available(self, queue_name: str, handler: Handler, limit: int = 50) -> int:
        if self.down:
            raise BrokerUnavailableError("RabbitMQ is unavailable")
        queue = self._queues.setdefault(queue_name, deque())
        processed = 0
        while queue and processed < limit:
            message = queue[0]
            try:
                handler(message)
            except Exception as exc:
                if is_invalid_event_error(exc):
                    # Jak basic_nack(requeue=False): wiadomość trafia do DLQ i nie blokuje kolejki.
                    self.dead_letters.append(queue.popleft())
                raise
            queue.popleft()
            processed += 1
        return processed

    def close(self) -> None:
        self.closed = True


class _BackgroundConsumer(threading.Thread):
    """Wątek konsumenta: własne połączenie, basic_consume, ponowne łączenie po awarii."""

    def __init__(self, broker: RabbitEventBroker, queue_name: str, routing_key: str, handler: Handler):
        super().__init__(name=f"consumer-{queue_name}", daemon=True)
        self.broker = broker
        self.queue_name = queue_name
        self.routing_key = routing_key
        self.handler = handler
        self.ready = threading.Event()  # ustawiane po zadeklarowaniu kolejki i powiązania
        self._stop_requested = threading.Event()
        self._connection = None
        self._channel = None

    def run(self) -> None:
        while not self._stop_requested.is_set():
            try:
                connection = self.broker._open_connection()
            except BrokerUnavailableError:
                logger.warning("RabbitMQ unavailable; consumer %s retries in %.0f s",
                               self.queue_name, RECONNECT_DELAY_SECONDS)
                self._stop_requested.wait(RECONNECT_DELAY_SECONDS)
                continue
            try:
                channel = connection.channel()
                self.broker._declare_queue(channel, self.queue_name, self.routing_key)
                channel.basic_qos(prefetch_count=PREFETCH_COUNT)
                channel.basic_consume(queue=self.queue_name, on_message_callback=self._on_message)
                self._connection, self._channel = connection, channel
                self.ready.set()
                logger.info("Consumer %s started (routing key %s)", self.queue_name, self.routing_key)
                channel.start_consuming()  # blokuje do stop_consuming() albo zerwania połączenia
            except Exception:  # noqa: BLE001 - każdy błąd połączenia kończy się ponowną próbą
                logger.warning("Consumer %s lost connection; reconnecting", self.queue_name, exc_info=True)
            finally:
                self._connection, self._channel = None, None
                try:
                    if connection.is_open:
                        connection.close()
                except Exception:  # noqa: BLE001
                    pass
            if not self._stop_requested.is_set():
                self._stop_requested.wait(RECONNECT_DELAY_SECONDS)

    def _on_message(self, channel, method, _properties, body) -> None:
        try:
            event = json.loads(body.decode("utf-8"))
            self.handler(event)
        except Exception as exc:  # noqa: BLE001
            if is_invalid_event_error(exc):
                logger.warning("Invalid event in %s moved to %s: %s",
                               self.queue_name, DEAD_LETTER_QUEUE, exc)
                channel.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
            else:
                # Błąd chwilowy (np. zależność niedostępna): wiadomość wraca do kolejki.
                logger.exception("Handler failed for %s; message requeued", self.queue_name)
                channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
                channel.connection.sleep(1.0)  # bez gorącej pętli ponowień
        else:
            channel.basic_ack(delivery_tag=method.delivery_tag)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_requested.set()
        connection, channel = self._connection, self._channel
        if connection is not None and channel is not None:
            try:
                connection.add_callback_threadsafe(channel.stop_consuming)
            except Exception:  # noqa: BLE001 - połączenie mogło się już zamknąć
                pass
        self.join(timeout)


class RabbitEventBroker:
    """AMQP 0-9-1 publisher and consumer wrapper using pika."""

    def __init__(
        self,
        amqp_url: str | None = None,
        exchange_name: str = EXCHANGE_NAME,
    ) -> None:
        self.amqp_url = amqp_url or os.getenv(
            "RABBITMQ_URL", "amqp://guest:guest@127.0.0.1:5672/%2F"
        )
        self.exchange_name = exchange_name
        self._consumers: list[_BackgroundConsumer] = []

    def _open_connection(self):
        import pika

        params = pika.URLParameters(self.amqp_url)
        params.socket_timeout = 2.0
        # LAB5 (poprawka pakietu): pika (sprawdzone 1.4.4) ma atrybut blocked_connection_timeout;
        # "BlockedConnectionTimeout" rzucał AttributeError i przerywał start usługi.
        params.blocked_connection_timeout = 2.0
        try:
            return pika.BlockingConnection(params)
        except Exception as exc:
            raise BrokerUnavailableError("RabbitMQ is unavailable") from exc

    def _declare_exchange(self, channel) -> None:
        channel.exchange_declare(exchange=self.exchange_name, exchange_type="topic", durable=True)

    def _declare_queue(self, channel, queue_name: str, routing_key: str | None = None) -> None:
        """Jedyne miejsce deklaracji kolejki konsumenta (zawsze te same argumenty)."""
        self._declare_exchange(channel)
        channel.exchange_declare(
            exchange=DEAD_LETTER_EXCHANGE, exchange_type="fanout", durable=True
        )
        channel.queue_declare(queue=DEAD_LETTER_QUEUE, durable=True)
        channel.queue_bind(exchange=DEAD_LETTER_EXCHANGE, queue=DEAD_LETTER_QUEUE)
        channel.queue_declare(
            queue=queue_name,
            durable=True,
            arguments={"x-dead-letter-exchange": DEAD_LETTER_EXCHANGE},
        )
        if routing_key is not None:
            channel.queue_bind(exchange=self.exchange_name, queue=queue_name, routing_key=routing_key)

    def bind_queue(self, queue_name: str, routing_key: str) -> None:
        connection = self._open_connection()
        try:
            self._declare_queue(connection.channel(), queue_name, routing_key)
        except Exception as exc:
            raise BrokerUnavailableError("Failed to declare queue or binding") from exc
        finally:
            if connection.is_open:
                connection.close()

    def start_consumer(self, queue_name: str, routing_key: str, handler: Handler) -> _BackgroundConsumer:
        """Uruchamia konsumenta w tle. Nie blokuje startu usługi, gdy RabbitMQ jeszcze nie działa."""
        consumer = _BackgroundConsumer(self, queue_name, routing_key, handler)
        consumer.start()
        self._consumers.append(consumer)
        return consumer

    def publish(self, routing_key: str, event: dict[str, Any]) -> None:
        import pika

        connection = self._open_connection()
        try:
            channel = connection.channel()
            self._declare_exchange(channel)
            body = json.dumps(event).encode("utf-8")
            channel.basic_publish(
                exchange=self.exchange_name,
                routing_key=routing_key,
                body=body,
                properties=pika.BasicProperties(
                    content_type="application/json",
                    delivery_mode=pika.DeliveryMode.Persistent,
                    message_id=str(event.get("event_id", "")),
                ),
            )
        except Exception as exc:
            raise BrokerUnavailableError("Failed to publish event to RabbitMQ") from exc
        finally:
            if connection.is_open:
                connection.close()

    def consume_available(self, queue_name: str, handler: Handler, limit: int = 50) -> int:
        """Ręczne pobranie oczekujących wiadomości (diagnostyka i testy; zwykle robi to wątek w tle)."""
        connection = self._open_connection()
        processed = 0
        try:
            channel = connection.channel()
            self._declare_queue(channel, queue_name)
            while processed < limit:
                method_frame, _properties, body = channel.basic_get(
                    queue=queue_name, auto_ack=False
                )
                if method_frame is None:
                    break
                try:
                    event = json.loads(body.decode("utf-8"))
                    handler(event)
                except Exception as exc:
                    # Błędna treść -> DLQ (requeue=False), błąd chwilowy -> z powrotem do kolejki.
                    channel.basic_nack(
                        delivery_tag=method_frame.delivery_tag,
                        requeue=not is_invalid_event_error(exc),
                    )
                    raise
                else:
                    channel.basic_ack(delivery_tag=method_frame.delivery_tag)
                    processed += 1
            return processed
        except BrokerUnavailableError:
            raise
        except (ValueError, LookupError):
            # Błąd treści zdarzenia zgłoszony przez handler nie jest awarią brokera (-> 422, nie 503).
            raise
        except Exception as exc:
            raise BrokerUnavailableError("Failed to consume from RabbitMQ") from exc
        finally:
            if connection.is_open:
                connection.close()

    def close(self) -> None:
        for consumer in self._consumers:
            consumer.stop()
        self._consumers.clear()
