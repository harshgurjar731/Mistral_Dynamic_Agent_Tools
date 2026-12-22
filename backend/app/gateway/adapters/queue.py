"""
The queue adapter (design §4.6.4): publish to and receive from a message
queue as gateway operations.

Connection ``config``::

    {"broker": "redis" | "amqp" | "sqs", "queues": ["orders.confirmed", …],
     "region"?: "eu-west-1"}             # sqs

The connection's credential is the broker URL (``redis://…``, ``amqp://…``)
or, for SQS, ``<access key id>:<secret access key>``. Only the queues the
connection lists can be used.

Built-in operations:

* ``publish`` — ``{"queue", "message", "message_id"?}``: effect ``external``,
  idempotency ``ledger`` (the gateway's key is sent as the message id, so a
  consumer can drop a repeat). A dry run renders the message and sends nothing.
* ``receive`` — ``{"queue", "max_messages"?}``: takes up to ``max_messages``
  (default 10, at most 100) off the queue — effect ``write``, since a message
  received is gone for other consumers.

The broker clients (``redis``, ``pika``, ``boto3``) are imported when used; a
missing one is a ``configuration_error`` naming the package to install.
Tests replace :data:`clients` with their own factory.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, ClassVar, Optional

from app.gateway.adapters.base import Secret, TestResult
from app.gateway.envelope import AdapterResult, Cost, Effect

MAX_RECEIVE = 100
_PACKAGES = {"redis": "redis", "amqp": "pika", "sqs": "boto3"}


class Broker:
    """What a broker client offers the adapter."""

    def publish(self, queue: str, body: str, message_id: str) -> None: ...

    def receive(self, queue: str, max_messages: int) -> list[str]: ...

    def ping(self) -> None: ...


class _Redis(Broker):
    def __init__(self, url: str):
        import redis  # noqa: PLC0415

        self._r = redis.Redis.from_url(url, socket_timeout=10)

    def publish(self, queue, body, message_id):
        self._r.rpush(queue, body)

    def receive(self, queue, max_messages):
        out = []
        for _ in range(max_messages):
            item = self._r.lpop(queue)
            if item is None:
                break
            out.append(item.decode("utf-8", errors="replace") if isinstance(item, bytes) else str(item))
        return out

    def ping(self):
        self._r.ping()


class _Amqp(Broker):
    def __init__(self, url: str):
        import pika  # noqa: PLC0415

        self._pika = pika
        self._params = pika.URLParameters(url)

    def _channel(self):
        conn = self._pika.BlockingConnection(self._params)
        return conn, conn.channel()

    def publish(self, queue, body, message_id):
        conn, ch = self._channel()
        try:
            ch.basic_publish(exchange="", routing_key=queue, body=body.encode("utf-8"),
                             properties=self._pika.BasicProperties(message_id=message_id, delivery_mode=2))
        finally:
            conn.close()

    def receive(self, queue, max_messages):
        conn, ch = self._channel()
        out = []
        try:
            for _ in range(max_messages):
                method, _props, body = ch.basic_get(queue=queue, auto_ack=True)
                if method is None:
                    break
                out.append(body.decode("utf-8", errors="replace"))
        finally:
            conn.close()
        return out

    def ping(self):
        conn, _ = self._channel()
        conn.close()


class _Sqs(Broker):
    def __init__(self, credential: str, region: str):
        import boto3  # noqa: PLC0415

        key, _, secret = credential.partition(":")
        self._sqs = boto3.client("sqs", region_name=region or None, aws_access_key_id=key or None,
                                 aws_secret_access_key=secret or None)

    def _url(self, queue):
        return self._sqs.get_queue_url(QueueName=queue)["QueueUrl"]

    def publish(self, queue, body, message_id):
        extra = {"MessageDeduplicationId": message_id[:128], "MessageGroupId": "workflow"} \
            if queue.endswith(".fifo") else {}
        self._sqs.send_message(QueueUrl=self._url(queue), MessageBody=body, **extra)

    def receive(self, queue, max_messages):
        url, out = self._url(queue), []
        while len(out) < max_messages:
            got = self._sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=min(10, max_messages - len(out)),
                                            WaitTimeSeconds=1).get("Messages") or []
            if not got:
                break
            for m in got:
                out.append(m.get("Body") or "")
                self._sqs.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])
        return out

    def ping(self):
        self._sqs.list_queues(MaxResults=1)


def _default_clients(conn, secret: Secret) -> Broker:
    broker = str((conn.config or {}).get("broker") or "")
    if broker == "redis":
        return _Redis(secret.reveal())
    if broker == "amqp":
        return _Amqp(secret.reveal())
    if broker == "sqs":
        return _Sqs(secret.reveal(), str((conn.config or {}).get("region") or ""))
    raise ValueError(f"Unknown broker '{broker}': use redis, amqp or sqs.")


#: ``(conn, secret) -> Broker``; replaced in tests.
clients: Callable[[Any, Secret], Broker] = _default_clients


def _decode(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


class QueueAdapter:
    kind: ClassVar[str] = "queue"
    supports: ClassVar[frozenset] = frozenset()
    config_schema: ClassVar[dict] = {"type": "object", "required": ["broker", "queues"],
                                     "properties": {"broker": {"type": "string", "enum": ["redis", "amqp", "sqs"]},
                                                    "queues": {"type": "array", "items": {"type": "string"}},
                                                    "region": {"type": "string"}}}

    def _broker(self, conn, secret: Secret) -> tuple[Optional[Broker], Optional[AdapterResult]]:
        try:
            return clients(conn, secret), None
        except ImportError:
            package = _PACKAGES.get(str((conn.config or {}).get("broker") or ""), "the broker's client")
            return None, AdapterResult.error("configuration_error",
                                             f"The {package} package is not installed on the gateway.")
        except ValueError as e:
            return None, AdapterResult.error("configuration_error", str(e))

    def _queue(self, conn, args: dict) -> tuple[str, Optional[AdapterResult]]:
        queue = str((args or {}).get("queue") or "")
        allowed = [str(q) for q in (conn.config or {}).get("queues") or []]
        if not queue:
            return "", AdapterResult.error("validation_error", "Name the queue.")
        if queue not in allowed:
            return "", AdapterResult.error("not_permitted", f"Connection {conn.name} does not list queue "
                                                            f"'{queue}' (it lists {', '.join(allowed) or 'none'}).")
        return queue, None

    def execute(self, conn, secret: Secret, op, args: dict, ctx, key: Optional[str]) -> AdapterResult:
        started = time.monotonic()
        queue, refused = self._queue(conn, args)
        if refused:
            return refused
        broker, failed = self._broker(conn, secret)
        if failed:
            return failed
        try:
            if op.name == "publish":
                message = (args or {}).get("message")
                body = message if isinstance(message, str) else json.dumps(message, default=str)
                message_id = str((args or {}).get("message_id") or key or "")
                broker.publish(queue, body, message_id)
                return AdapterResult(ok=True, data={"queue": queue, "message_id": message_id or None},
                                     effects=[Effect(entity=queue, action="publish", count=1)],
                                     cost=Cost(calls=1, ms=int((time.monotonic() - started) * 1000)))
            if op.name == "receive":
                n = max(1, min(int((args or {}).get("max_messages") or 10), MAX_RECEIVE))
                got = broker.receive(queue, n)
                return AdapterResult(ok=True, data={"queue": queue, "messages": [_decode(m) for m in got]},
                                     effects=[Effect(entity=queue, action="delete", count=len(got))] if got else [],
                                     cost=Cost(calls=1, ms=int((time.monotonic() - started) * 1000)))
        except Exception as e:  # noqa: BLE001 — the broker's own error, without its URL
            return AdapterResult.error("upstream_error", f"The broker refused the call: {type(e).__name__}.",
                                       retryable=True)
        return AdapterResult.error("not_found", f"No queue operation '{op.name}'.")

    def execute_many(self, conn, secret, items: list, ctx, transaction: bool) -> list:
        if transaction:
            return [AdapterResult.error("not_permitted", "Queue calls cannot run in one transaction.") for _ in items]
        return [self.execute(conn, secret, op, args, ctx, None) for op, args in items]

    def simulate(self, conn, secret, op, args: dict, ctx) -> AdapterResult:
        queue, refused = self._queue(conn, args)
        if refused:
            return refused
        if op.name == "receive":
            return AdapterResult(ok=True, data={"queue": queue, "messages": [], "simulated": True})
        return AdapterResult(ok=True, data={"simulated": True, "request": self.canonical_request(op, args)},
                             effects=[Effect(entity=queue, action="publish", count=1)])

    def probe(self, conn, secret, op, args, ctx) -> Optional[bool]:
        return None

    def check_output(self, op, data: Any) -> list[str]:
        return []

    def canonical_request(self, op, args: dict) -> dict:
        return {"operation": op.name, "queue": (args or {}).get("queue"), "message": (args or {}).get("message")}

    def secret_values(self, secret: Secret) -> dict[str, str]:
        if not secret.reveal():
            return {}
        out = {secret.name: secret.reveal()}
        _, _, password = secret.reveal().rpartition(":")
        if "@" in password:
            password = password.split("@", 1)[0]
        if len(password) >= 4:
            out[f"{secret.name}:password"] = password
        return out

    def test(self, conn, secret: Secret) -> TestResult:
        started = time.monotonic()
        broker, failed = self._broker(conn, secret)
        if failed:
            return TestResult(False, failed.message)
        try:
            broker.ping()
        except Exception as e:  # noqa: BLE001
            return TestResult(False, f"The broker could not be reached: {type(e).__name__}.")
        return TestResult(True, "The broker answered.", int((time.monotonic() - started) * 1000))

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict:
        return {"operations": [], "title": f"{(conn.config or {}).get('broker')} queues"}

    def builtin_operations(self, conn) -> list:
        from app.gateway.operations import OperationInfo

        queues = {"type": "string", "enum": [str(q) for q in (conn.config or {}).get("queues") or []]}
        return [
            OperationInfo(ref=f"{conn.name}.publish", connection=conn.name, name="publish", source="builtin",
                          effect="external", idempotency="ledger",
                          input_schema={"type": "object", "required": ["queue", "message"],
                                        "properties": {"queue": queues, "message": {},
                                                       "message_id": {"type": "string"}}}),
            OperationInfo(ref=f"{conn.name}.receive", connection=conn.name, name="receive", source="builtin",
                          effect="write", idempotency="none",
                          input_schema={"type": "object", "required": ["queue"],
                                        "properties": {"queue": queues,
                                                       "max_messages": {"type": "integer", "minimum": 1,
                                                                        "maximum": MAX_RECEIVE}}}),
        ]


__all__ = ["QueueAdapter", "Broker", "clients"]
