"""
PII classification and masking (design §6.7).

Each field is classed ``none | contact | identity | financial | health | secret``
from its name (with the entity for context), from its values in samples
(email pattern, Luhn-valid card numbers, IBAN checksum) and from an API's
``format: email``. Samples and statistics are stored masked:

    contact                         partial   j***@example.com, +44 *** *** 123
    identity, financial, health     hashed    h:3f2a9c1d (same input → same output per workspace)
    secret                          dropped   None

Business keys and codes are not PII and are kept as they are, so joins and
lookups on samples still work. A person may correct a class on the system page
(``sys_entities.overrides``); corrections survive rediscovery.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any, Iterable, Optional

PII_CLASSES = ("none", "contact", "identity", "financial", "health", "secret")

_SECRET = re.compile(r"(password|passwd|secret|api_?key|token|private_key|credential|pin_code)", re.I)
_FINANCIAL = re.compile(r"(iban|bic|swift|account_?(no|number)|card_?(no|number)|cvv|routing|sort_?code|"
                        r"bank_?account)", re.I)
_IDENTITY = re.compile(r"(ssn|social_security|national_?id|passport|tax_?id|vat_?id|driver_?licen|"
                       r"date_of_birth|birth_?date|\bdob\b|gender|nationality)", re.I)
_HEALTH = re.compile(r"(diagnos|medical|health|allerg|prescription|disability)", re.I)
_CONTACT = re.compile(r"(e_?mail|phone|mobile|fax|street|address|postcode|postal_?code|zip_?code|"
                      r"first_?name|last_?name|full_?name|surname|contact_?name|acknowledged_by|"
                      r"signed_by|person)", re.I)
#: ``name`` alone is a person's only on entities about people.
_PEOPLE = re.compile(r"(customer|contact|employee|person|user|patient|member|staff|driver|signer|people)",
                     re.I)

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)
_IBAN = re.compile(r"^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$")


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _iban_ok(text: str) -> bool:
    s = text.replace(" ", "").upper()
    if not _IBAN.match(s):
        return False
    moved = s[4:] + s[:4]
    number = "".join(str(int(c, 36)) for c in moved)
    return int(number) % 97 == 1


def classify(entity: str, field: str, values: Iterable[Any] = (), *, fmt: str = "") -> str:
    """The PII class of ``entity.field`` from its name, format and sample values."""
    name = field or ""
    if _SECRET.search(name):
        return "secret"
    if re.search(r"(^|_)(id|no|code|key|ref|uuid)$", name.lower()):
        # A key or reference (address_id, ship_to_address_id): masking it would
        # break the joins a copy must keep. The row it points to is masked.
        return "none"
    if _FINANCIAL.search(name):
        return "financial"
    if _IDENTITY.search(name):
        return "identity"
    if _HEALTH.search(name):
        return "health"
    if fmt == "email" or _CONTACT.search(name):
        return "contact"
    if name.lower() in ("name", "display_name") and _PEOPLE.search(entity or ""):
        return "contact"
    texts = [str(v) for v in values if isinstance(v, str) and v.strip()][:50]
    if texts:
        if sum(1 for t in texts if _EMAIL.match(t.strip())) >= max(1, len(texts) // 2):
            return "contact"
        digits = [re.sub(r"[ -]", "", t) for t in texts]
        if sum(1 for d in digits if d.isdigit() and 13 <= len(d) <= 19 and _luhn(d)) >= max(1, len(texts) // 2):
            return "financial"
        if sum(1 for t in texts if _iban_ok(t)) >= max(1, len(texts) // 2):
            return "financial"
    return "none"


def _hash(value: Any, salt: str) -> str:
    digest = hmac.new(salt.encode("utf-8"), str(value).encode("utf-8"), hashlib.sha256).hexdigest()
    return f"h:{digest[:10]}"


def _partial(value: Any) -> Any:
    text = str(value)
    if _EMAIL.match(text):
        local, _, domain = text.partition("@")
        return f"{local[:1]}***@{domain}"
    if len(text) <= 3:
        return "***"
    digits = sum(c.isdigit() for c in text)
    if digits >= 6:
        return re.sub(r"\d", "*", text[:-3]) + text[-3:]
    words = text.split()
    return " ".join(w[:1] + "***" for w in words) if words else "***"


def mask_value(value: Any, pii: str, salt: str) -> Any:
    if value is None or pii in ("none", "", None):
        return value
    if pii == "secret":
        return None
    if pii == "contact":
        return _partial(value)
    return _hash(value, salt)


def mask_rows(rows: list[dict], classes: dict[str, str], salt: str) -> list[dict]:
    """Rows with every PII field masked; fields of class ``secret`` removed."""
    out = []
    for row in rows:
        masked = {}
        for key, value in row.items():
            pii = classes.get(key, "none")
            if pii == "secret":
                continue
            masked[key] = mask_value(value, pii, salt)
        out.append(masked)
    return out


def workspace_salt(workspace_id: Optional[str]) -> str:
    """A per-workspace salt, derived from the platform's secret key when there is one."""
    import os

    base = os.environ.get("VAULT_MASTER_KEY") or os.environ.get("SECRET_KEY") or "platform-masking"
    return hashlib.sha256(f"{base}|{workspace_id or ''}".encode()).hexdigest()
