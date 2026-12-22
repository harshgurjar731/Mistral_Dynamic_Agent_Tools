"""
The mail adapter (design §4.6.5): send mail through an SMTP server.

Connection ``config``::

    {"host": "smtp.example.com", "port": 587, "security": "starttls" | "ssl" | "none",
     "from": "workflows@example.com", "allowed_recipient_domains": ["example.com"],
     "private_network": false}

``auth`` ``basic`` with the vault entry "user:password", or ``none`` for a
relay that needs no login. One built-in, ``send`` (effect external): to, cc,
subject, body (text). A dry run renders the message and sends nothing; the
idempotency ledger keeps a retried step from sending twice.

The SMTP host passes the egress address check (no private or metadata
addresses unless an administrator marked the connection ``private_network``).
"""

from __future__ import annotations

import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from typing import Any, ClassVar, Optional

from app.gateway.adapters import egress
from app.gateway.adapters.base import Secret, TestResult
from app.gateway.envelope import AdapterResult, Cost, Effect

SEND_INPUT = {"type": "object", "required": ["to", "subject", "body"], "properties": {
    "to": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 50},
    "cc": {"type": "array", "items": {"type": "string"}, "maxItems": 50},
    "subject": {"type": "string", "maxLength": 998},
    "body": {"type": "string", "maxLength": 1_000_000}}}


def _domain(address: str) -> str:
    return address.rsplit("@", 1)[-1].strip().lower() if "@" in address else ""


class MailAdapter:
    kind: ClassVar[str] = "mail"
    supports: ClassVar[frozenset] = frozenset()
    config_schema: ClassVar[dict] = {"type": "object", "required": ["host", "from"], "properties": {
        "host": {"type": "string"}, "port": {"type": "integer"}, "security": {"type": "string"},
        "from": {"type": "string"}, "allowed_recipient_domains": {"type": "array"},
        "private_network": {"type": "boolean"}}}

    def builtin_operations(self, conn) -> list:
        from app.gateway.operations import OperationInfo

        return [OperationInfo(ref=f"{conn.name}.send", connection=conn.name, name="send", source="builtin",
                              effect="external", idempotency="ledger", input_schema=SEND_INPUT,
                              definition={"builtin": "send", "description": "Send one text email."})]

    def message(self, conn, args: dict) -> EmailMessage:
        cfg = conn.config or {}
        recipients = [str(a).strip() for a in [*(args.get("to") or []), *(args.get("cc") or [])]]
        for address in recipients:
            if "@" not in address or any(c in address for c in "\r\n,;<>"):
                raise ValueError(f"'{address[:80]}' is not one email address.")
        allowed = [str(d).lower() for d in cfg.get("allowed_recipient_domains") or []]
        if allowed:
            outside = [a for a in recipients if _domain(a) not in allowed]
            if outside:
                raise PermissionError(f"{', '.join(outside[:3])}: mail may only go to "
                                      f"{', '.join(allowed)} from {conn.name}.")
        subject = str(args.get("subject") or "")
        if "\r" in subject or "\n" in subject:
            raise ValueError("The subject may not contain a line break.")
        msg = EmailMessage()
        msg["From"] = str(cfg.get("from") or "")
        msg["To"] = ", ".join(str(a) for a in args.get("to") or [])
        if args.get("cc"):
            msg["Cc"] = ", ".join(str(a) for a in args["cc"])
        msg["Subject"] = subject
        msg.set_content(str(args.get("body") or ""))
        return msg

    def _connect(self, conn, timeout: float):
        cfg = conn.config or {}
        host, port = str(cfg.get("host") or ""), int(cfg.get("port") or 587)
        security = str(cfg.get("security") or "starttls")
        for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
            problem = egress.address_problem(info[4][0], private_network=bool(cfg.get("private_network")))
            if problem:
                raise egress.EgressError(f"{host} resolves to {problem}; mail is not sent there.")
        context = ssl.create_default_context()
        if security == "ssl":
            return smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
        smtp = smtplib.SMTP(host, port, timeout=timeout)
        if security == "starttls":
            smtp.starttls(context=context)
        return smtp

    def execute(self, conn, secret: Secret, op, args: dict, ctx, key: Optional[str]) -> AdapterResult:
        if op.name != "send":
            return AdapterResult.error("not_found", f"The mail adapter has no operation '{op.name}'.")
        started = time.monotonic()
        try:
            msg = self.message(conn, args)
            if key:
                msg["Message-ID"] = f"<{key[:60]}@workflow-gateway>"
            with self._connect(conn, max(1.0, ctx.remaining_ms() / 1000)) as smtp:
                if secret.reveal():
                    user, _, password = secret.reveal().partition(":")
                    smtp.login(user, password)
                refused = smtp.send_message(msg)
        except PermissionError as e:
            return AdapterResult.error("not_permitted", str(e))
        except egress.EgressError as e:
            return AdapterResult.error("not_permitted", str(e))
        except ValueError as e:
            return AdapterResult.error("validation_error", str(e))
        except smtplib.SMTPAuthenticationError:
            return AdapterResult.error("auth_error", "The mail server did not accept the connection's login.")
        except smtplib.SMTPRecipientsRefused as e:
            return AdapterResult.error("validation_error", f"The mail server refused every recipient: "
                                                           f"{', '.join(list(e.recipients)[:5])}.")
        except (socket.timeout, TimeoutError):
            return AdapterResult.error("timeout", "The mail server did not answer in time.", retryable=True)
        except (smtplib.SMTPException, OSError) as e:
            return AdapterResult.error("network_error", f"Mail could not be sent: {type(e).__name__}.",
                                       retryable=True)
        return AdapterResult(ok=True, data={"sent": True, "refused": sorted(refused or {})},
                             effects=[Effect(entity="email", action="send", count=1)],
                             cost=Cost(calls=1, ms=int((time.monotonic() - started) * 1000)))

    def execute_many(self, conn, secret, items: list, ctx, transaction: bool) -> list:
        return [self.execute(conn, secret, op, args, ctx, None) for op, args in items]

    def simulate(self, conn, secret, op, args: dict, ctx) -> AdapterResult:
        try:
            msg = self.message(conn, args)
        except PermissionError as e:
            return AdapterResult.error("not_permitted", str(e))
        except ValueError as e:
            return AdapterResult.error("validation_error", str(e))
        return AdapterResult(ok=True, data={"simulated": True, "message": {
            "from": msg["From"], "to": msg["To"], "cc": msg["Cc"], "subject": msg["Subject"],
            "body": msg.get_content()}}, effects=[Effect(entity="email", action="send", count=1)])

    def probe(self, conn, secret, op, args, ctx) -> Optional[bool]:
        return None

    def check_output(self, op, data: Any) -> list[str]:
        return []

    def canonical_request(self, op, args: dict) -> dict:
        return {"op": op.name, **args}

    def secret_values(self, secret: Secret) -> dict[str, str]:
        if not secret.reveal():
            return {}
        _, _, password = secret.reveal().partition(":")
        return {secret.name: secret.reveal(), **({f"{secret.name}:password": password} if len(password) >= 4 else {})}

    def test(self, conn, secret: Secret) -> TestResult:
        started = time.monotonic()
        try:
            with self._connect(conn, 10.0) as smtp:
                if secret.reveal():
                    user, _, password = secret.reveal().partition(":")
                    smtp.login(user, password)
                smtp.noop()
        except Exception as e:  # noqa: BLE001
            return TestResult(False, f"The mail server could not be used: {type(e).__name__}.")
        return TestResult(True, "The mail server accepted the connection.", int((time.monotonic() - started) * 1000))

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict:
        return {"operations": []}
