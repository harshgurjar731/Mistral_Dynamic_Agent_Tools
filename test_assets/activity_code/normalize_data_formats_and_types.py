import datetime
import json
import math
import re

_MARKER = "(text written by an earlier step)"
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_KEY_CLEAN_RE = re.compile(r"[^a-z0-9]")
_CURRENCY_RE = re.compile(r"(?i)rs\.?|inr|\u20b9")
_WHITESPACE_RE = re.compile(r"\s+")
_ISO_DATETIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?$"
)
_DD_MON_YYYY_RE = re.compile(r"^(\d{1,2})-([A-Za-z]{3})-(\d{4})$")
_DAY_FIRST_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y")
_MONTH_ABBR = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_PRICE_SYNONYMS = {
    "material": "material_id",
    "materialid": "material_id",
    "description": "material_description",
    "materialdescription": "material_description",
    "baseuom": "base_uom",
    "uom": "base_uom",
    "hsncode": "hsn_code",
    "hsn": "hsn_code",
    "gstratepercent": "gst_rate_percent",
    "gstrate": "gst_rate_percent",
    "gst": "gst_rate_percent",
    "listpriceinr": "list_price_inr",
    "listprice": "list_price_inr",
    "price": "list_price_inr",
    "contractpriceinr": "contract_price_inr",
    "contractprice": "contract_price_inr",
    "pricevalidfrom": "price_valid_from",
    "validfrom": "price_valid_from",
    "pricevalidto": "price_valid_to",
    "validto": "price_valid_to",
    "supplyingplant": "supplying_plant",
}

_STOCK_SYNONYMS = {
    "rowkind": "row_kind",
    "material": "material_id",
    "materialid": "material_id",
    "destinationstatecode": "destination_state_code",
    "state": "destination_state_code",
    "stockqty": "stock_qty",
    "reservedqty": "reserved_qty",
    "availabletopromiseqty": "available_to_promise_qty",
    "atp": "available_to_promise_qty",
    "transitdays": "transit_days",
    "snapshotdate": "snapshot_date",
    "snapshotist": "snapshot_date",
    "snapshotts": "snapshot_date",
    "snapshotdateist": "snapshot_date",
    "snapshotdatetime": "snapshot_date",
    "snapshotdatetimeist": "snapshot_date",
    "snapshottimestamp": "snapshot_date",
    "snapshottimestampist": "snapshot_date",
    "snapshot": "snapshot_date",
    "description": "material_description",
    "materialdescription": "material_description",
    "unrestrictedstock": "stock_qty",
    "reservedforexistingorders": "reserved_qty",
    "availabletopromise": "available_to_promise_qty",
    "plant": "plant",
    "uom": "uom",
    "statecode": "destination_state_code",
    "destinationstate": "destination_state",
    "mode": "mode",
}
_STOCK_PREFIXES = (
    ("plannedreceipts", "planned_receipts"),
    ("transitcalendardays", "transit_days"),
)

_POLICY_SYNONYMS = {
    "rowkind": "row_kind",
    "termskey": "terms_key",
    "termsdescription": "terms_description",
    "netdays": "net_days",
    "rulecode": "rule_code",
    "ruletext": "rule_text",
    "salesorg": "sales_org",
    "distributionchannel": "distribution_channel",
    "shippingpoint": "shipping_point",
    "code": "terms_key",
    "description": "terms_description",
    "policy": "policy_name",
    "policyname": "policy_name",
    "rule": "rule_text",
}
_POLICY_PREFIXES = (("standard", "standard_flag"),)

# Policy names in the document -> the rule codes the workflow uses.
_RULE_CODES = {
    "pricecheck": "PRICE_CHECK",
    "duplicatepocheck": "DUPLICATE_PO",
    "completeness": "COMPLETENESS",
    "availabilityatp": "ATP",
    "creditcheck": "CREDIT",
    "acknowledgementsla": "ACK_SLA",
    "masterdatachangecontrol": "MAKER_CHECKER",
    "sanctionsscreening": "SANCTIONS",
    "taxdetermination": "TAX",
}

# "Field | Value" rows of the sales area sheet -> output property.
_SALES_AREA_FIELDS = {
    "salesorganisation": "sales_org",
    "salesorganization": "sales_org",
    "salesorg": "sales_org",
    "distributionchannel": "distribution_channel",
    "shippingpoint": "shipping_point",
}

_SANCTIONS_SYNONYMS = {
    "partyname": "party_name",
    "partytype": "party_type",
    "country": "country",
    "listname": "list_name",
    "remarks": "remarks",
    "listdate": "list_date",
    "name": "party_name",
    "entryname": "party_name",
    "list": "list_name",
    "listentryid": "list_entry_id",
    "alias": "alias",
    "datelisted": "date_listed",
    "sourcenote": "source_note",
}

_DATE_FIELDS = frozenset(
    {"price_valid_from", "price_valid_to", "snapshot_date", "list_date", "date_listed"}
)
_PERCENT_FIELDS = frozenset({"gst_rate_percent"})
_PRICE_FIELDS = frozenset({"list_price_inr", "contract_price_inr"})
_QTY_FIELDS = frozenset(
    {
        "stock_qty",
        "reserved_qty",
        "available_to_promise_qty",
        "transit_days",
        "net_days",
        "planned_receipts",
    }
)
_CODE_FIELDS = frozenset(
    {
        "material_id",
        "hsn_code",
        "destination_state_code",
        "sales_org",
        "distribution_channel",
        "shipping_point",
        "terms_key",
        "rule_code",
    }
)
_MARKER_FIELDS = frozenset({"country", "remarks"})
_TEXT_FIELDS = frozenset(
    {
        "material_description",
        "base_uom",
        "terms_description",
        "rule_text",
        "policy_name",
        "party_name",
        "list_name",
    }
)

_STOCK_ROW_KINDS = ("stock", "transit_time")
_POLICY_ROW_KINDS = ("payment_terms", "policy_rule", "sales_area")


class _FieldError(Exception):
    def __init__(self, field, message):
        super().__init__(field + ": " + message)
        self.field = field
        self.message = message


def _error(error_type, message, detail):
    return {
        "status": "error",
        "error_type": error_type,
        "message": message,
        "detail": detail,
    }


def _validation_error(field, message):
    text = field + ": " + message
    return _error("validation_error", text, text)


def _normalize_key(key):
    return _KEY_CLEAN_RE.sub("", key.lower())


def _apply_alias_map(row, synonyms, price_prefixes=False, prefixes=()):
    mapped = {}
    for key, value in row.items():
        if not isinstance(key, str):
            continue
        norm = _normalize_key(key)
        canonical = synonyms.get(norm)
        if canonical is None and price_prefixes:
            if norm.startswith("listprice"):
                canonical = "list_price_inr"
            elif norm.startswith("contractprice"):
                canonical = "contract_price_inr"
        if canonical is None:
            for prefix, name in prefixes:
                if norm.startswith(prefix):
                    canonical = name
                    break
        out_key = key if canonical is None else canonical
        if out_key not in mapped:
            mapped[out_key] = value
    return mapped


def _is_note_row(row):
    """A row of a "Notes" sheet: commentary, not data."""
    return isinstance(row, dict) and {
        _normalize_key(k) for k in row if isinstance(k, str)
    } in ({"note"}, {"notes"})


def _as_object(value, field):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            raise _FieldError(
                field, "expected an object; the string value is not valid JSON"
            )
        if isinstance(parsed, dict):
            return parsed
        raise _FieldError(
            field, "expected an object; the JSON string does not decode to an object"
        )
    raise _FieldError(field, "expected an object, got " + type(value).__name__)


def _as_list(value, field):
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            raise _FieldError(
                field, "expected an array; the string value is not valid JSON"
            )
        if isinstance(parsed, list):
            return parsed
        raise _FieldError(
            field, "expected an array; the JSON string does not decode to an array"
        )
    raise _FieldError(field, "expected an array, got " + type(value).__name__)


def _as_row(row, where):
    if isinstance(row, dict):
        return row
    if isinstance(row, str):
        try:
            parsed = json.loads(row)
        except (ValueError, TypeError):
            raise _FieldError(
                where,
                "expected each row to be an object; the string value is not valid JSON",
            )
        if isinstance(parsed, dict):
            return parsed
        raise _FieldError(
            where,
            "expected each row to be an object; the JSON string does not decode to an object",
        )
    raise _FieldError(
        where, "expected each row to be an object, got " + type(row).__name__
    )


def _get_array(container, key, prefix):
    field = prefix + "." + key
    value = container.get(key)
    if value is None:
        raise _FieldError(field, "required array '" + key + "' is missing or null")
    return _as_list(value, field)


def _to_number(value, field, percent=False):
    if isinstance(value, bool):
        raise _FieldError(field, "expected a number, got boolean " + repr(value))
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except (OverflowError, ValueError):
            raise _FieldError(field, "expected a finite number, got " + repr(value))
        if not math.isfinite(number):
            raise _FieldError(field, "expected a finite number, got " + repr(value))
        return number
    if isinstance(value, str):
        cleaned = value.strip()
        if percent:
            cleaned = cleaned.replace("%", "")
        cleaned = _CURRENCY_RE.sub("", cleaned)
        cleaned = cleaned.replace(",", "")
        cleaned = _WHITESPACE_RE.sub("", cleaned)
        if cleaned == "":
            raise _FieldError(field, "expected a number, got " + repr(value))
        try:
            number = float(cleaned)
        except ValueError:
            raise _FieldError(field, "expected a number, got " + repr(value))
        if not math.isfinite(number):
            raise _FieldError(field, "expected a finite number, got " + repr(value))
        return number
    raise _FieldError(field, "expected a number, got " + type(value).__name__)


def _normalize_percent(value, field):
    return round(_to_number(value, field, percent=True), 2)


def _normalize_price(value, field):
    return round(_to_number(value, field), 2)


def _normalize_qty(value, field):
    number = _to_number(value, field)
    if number.is_integer():
        return int(number)
    return round(number, 2)


def _normalize_date(value, field):
    if not isinstance(value, str):
        raise _FieldError(field, "expected a date string, got " + type(value).__name__)
    text = value.strip()
    if _ISO_DATE_RE.match(text):
        return text
    for fmt in _DAY_FIRST_FORMATS:
        try:
            return datetime.datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    match = _DD_MON_YYYY_RE.match(text)
    if match:
        day = int(match.group(1))
        month = _MONTH_ABBR.get(match.group(2).lower())
        year = int(match.group(3))
        if month is not None:
            try:
                return datetime.date(year, month, day).isoformat()
            except ValueError:
                pass
    return value


def _normalize_timestamp(value, field):
    """A date, or a date with a time; the time is kept (YYYY-MM-DD HH:MM:SS)."""
    if isinstance(value, str):
        match = _ISO_DATETIME_RE.match(value.strip())
        if match:
            text = "{} {}:{}:{}".format(
                match.group(1), match.group(2), match.group(3), match.group(4) or "00"
            )
            try:
                datetime.datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                raise _FieldError(field, "not a real date and time: " + repr(value))
            return text
    return _normalize_date(value, field)


def _normalize_code(value, field):
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        raise _FieldError(field, "expected a code as text, got boolean " + repr(value))
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _FieldError(field, "expected a code as text, got " + repr(value))
        return str(int(value)) if value.is_integer() else str(value)
    raise _FieldError(field, "expected a code as text, got " + type(value).__name__)


def _normalize_enum(value, field, allowed):
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in allowed:
            return normalized
    raise _FieldError(
        field, "expected one of " + ", ".join(allowed) + ", got " + repr(value)
    )


def _process_value_into(out, key, value, where):
    field = where + "." + key
    if value is None:
        return
    if key in _DATE_FIELDS:
        if isinstance(value, str) and value.strip() == "":
            return
        if key == "snapshot_date":
            out[key] = _normalize_timestamp(value, field)
        else:
            out[key] = _normalize_date(value, field)
    elif key in _MARKER_FIELDS:
        if isinstance(value, str) and value.strip() == _MARKER:
            return
        out[key] = value
    elif key == "party_type":
        out[key] = value
    elif key in _PERCENT_FIELDS:
        if isinstance(value, str) and value.strip() == "":
            return
        out[key] = _normalize_percent(value, field)
    elif key in _PRICE_FIELDS:
        if isinstance(value, str) and value.strip() == "":
            return
        out[key] = _normalize_price(value, field)
    elif key in _QTY_FIELDS:
        if isinstance(value, str) and value.strip() == "":
            return
        out[key] = _normalize_qty(value, field)
    elif key in _CODE_FIELDS:
        out[key] = _normalize_code(value, field)
    elif key in _TEXT_FIELDS:
        if not isinstance(value, str):
            raise _FieldError(field, "expected a string, got " + type(value).__name__)
        out[key] = value
    else:
        out[key] = value


def _normalize_price_row(row, index):
    where = "extracted_documents.extracted_price_list_rows_json[" + str(index) + "]"
    row_obj = _as_row(row, where)
    mapped = _apply_alias_map(row_obj, _PRICE_SYNONYMS, price_prefixes=True)
    out = {}
    for key, value in mapped.items():
        _process_value_into(out, key, value, where)
    for name in ("material_id", "material_description", "base_uom", "hsn_code"):
        if not isinstance(out.get(name), str):
            raise _FieldError(
                where + "." + name,
                "required property '"
                + name
                + "' is missing or not a string after normalization",
            )
    for name in ("gst_rate_percent", "list_price_inr"):
        value = out.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _FieldError(
                where + "." + name,
                "required property '"
                + name
                + "' is missing or not a number after normalization",
            )
    return out


def _received(row):
    """The headings a refused row arrived with: a run shows only the start of a step's input."""
    shown = ["{}={!r}".format(str(k)[:60], v)[:110] for k, v in list(row.items())[:12]]
    return ". The row arrived with: " + ("; ".join(shown) or "no columns at all")


def _shared_snapshot_date(rows):
    """The snapshot date every dated row agrees on, or None.

    Transit times are printed on their own sheet, which has no snapshot column:
    they belong to the same snapshot as the stock rows of the file.
    """
    found = set()
    for index, row in enumerate(rows):
        where = "extracted_documents.extracted_stock_snapshot_rows_json[" + str(index) + "]"
        mapped = _apply_alias_map(
            _as_row(row, where), _STOCK_SYNONYMS, prefixes=_STOCK_PREFIXES
        )
        value = mapped.get("snapshot_date")
        if isinstance(value, str) and value.strip():
            found.add(_normalize_timestamp(value, where + ".snapshot_date"))
    return found.pop() if len(found) == 1 else None


def _normalize_stock_row(row, index, shared_date=None):
    where = "extracted_documents.extracted_stock_snapshot_rows_json[" + str(index) + "]"
    row_obj = _as_row(row, where)
    mapped = _apply_alias_map(row_obj, _STOCK_SYNONYMS, prefixes=_STOCK_PREFIXES)
    raw_kind = mapped.get("row_kind")
    if raw_kind is None or (isinstance(raw_kind, str) and raw_kind.strip() == ""):
        material_id = mapped.get("material_id")
        row_kind = "stock" if isinstance(material_id, str) else "transit_time"
    else:
        row_kind = _normalize_enum(raw_kind, where + ".row_kind", _STOCK_ROW_KINDS)
    out = {"row_kind": row_kind}
    for key, value in mapped.items():
        if key == "row_kind":
            continue
        _process_value_into(out, key, value, where)
    if row_kind == "transit_time" and "snapshot_date" not in out and shared_date:
        out["snapshot_date"] = shared_date
    if not isinstance(out.get("snapshot_date"), str):
        raise _FieldError(
            where + ".snapshot_date",
            "required property 'snapshot_date' is missing or not a string after normalization"
            + _received(row_obj),
        )
    return out


def _rule_code(policy_name):
    known = _RULE_CODES.get(_normalize_key(policy_name))
    if known:
        return known
    return re.sub(r"[^A-Z0-9]+", "_", policy_name.upper()).strip("_")


def _field_value_pair(row):
    """(field, value) of a "Field | Value" row, else None."""
    if not isinstance(row, dict):
        return None
    keys = {_normalize_key(k): v for k, v in row.items() if isinstance(k, str)}
    keys.pop("rowkind", None)
    if set(keys) == {"field", "value"} and isinstance(keys["field"], str):
        return keys["field"], keys["value"]
    return None


def _sales_area_row(pairs):
    """One sales_area row from the sheet's "Field | Value" rows."""
    out = {"row_kind": "sales_area"}
    for name, value in pairs:
        if value is None:
            continue
        key = _SALES_AREA_FIELDS.get(_normalize_key(name))
        if key:
            # "10 (Direct sales)" -> "10"
            text = str(value).strip()
            out[key] = text.split()[0] if text else text
        else:
            out[re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")] = value
    return out


def _normalize_policies_row(row, index):
    where = "extracted_documents.extracted_policies_rows_json[" + str(index) + "]"
    row_obj = _as_row(row, where)
    mapped = _apply_alias_map(row_obj, _POLICY_SYNONYMS, prefixes=_POLICY_PREFIXES)
    name = mapped.get("policy_name")
    if mapped.get("rule_code") is None and isinstance(name, str) and name.strip():
        mapped["rule_code"] = _rule_code(name)
    flag = mapped.get("standard_flag")
    if isinstance(flag, str) and flag.strip():
        mapped["standard_flag"] = flag.strip().lower().startswith("yes")
    raw_kind = mapped.get("row_kind")
    if raw_kind is None or (isinstance(raw_kind, str) and raw_kind.strip() == ""):
        if any(
            mapped.get(k) is not None
            for k in ("terms_key", "terms_description", "net_days")
        ):
            row_kind = "payment_terms"
        elif any(mapped.get(k) is not None for k in ("rule_code", "rule_text")):
            row_kind = "policy_rule"
        elif any(
            mapped.get(k) is not None
            for k in ("sales_org", "distribution_channel", "shipping_point")
        ):
            row_kind = "sales_area"
        else:
            row_kind = "policy_rule"
    else:
        row_kind = _normalize_enum(raw_kind, where + ".row_kind", _POLICY_ROW_KINDS)
    out = {"row_kind": row_kind}
    for key, value in mapped.items():
        if key == "row_kind":
            continue
        _process_value_into(out, key, value, where)
    return out


def _normalize_sanctions_row(row, index, list_date):
    where = "parsed_sanctions.sanctions_watchlist_rows[" + str(index) + "]"
    row_obj = _as_row(row, where)
    mapped = _apply_alias_map(row_obj, _SANCTIONS_SYNONYMS)
    out = {}
    for key, value in mapped.items():
        _process_value_into(out, key, value, where)
    for name in ("party_name", "party_type", "list_name"):
        if name not in out:
            raise _FieldError(
                where + "." + name,
                "required property '" + name + "' is missing after normalization",
            )
    out.pop("list_date", None)
    out["list_date"] = list_date
    return out


def run(**kwargs) -> dict:
    """Normalize extracted document rows and parsed sanctions rows into the typed normalized_data record holding the four normalized row arrays."""
    try:
        extracted = kwargs.get("extracted_documents")
        if extracted is None:
            return _validation_error(
                "extracted_documents",
                "required parameter 'extracted_documents' is missing or null",
            )
        extracted = _as_object(extracted, "extracted_documents")

        parsed = kwargs.get("parsed_sanctions")
        if parsed is None:
            return _validation_error(
                "parsed_sanctions",
                "required parameter 'parsed_sanctions' is missing or null",
            )
        parsed = _as_object(parsed, "parsed_sanctions")

        load_run_id = extracted.get("load_run_id")
        if not isinstance(load_run_id, str) or load_run_id == "":
            return _validation_error(
                "extracted_documents.load_run_id",
                "required property 'load_run_id' is missing or not a non-empty string",
            )
        model = extracted.get("model")
        if not isinstance(model, str) or model == "":
            return _validation_error(
                "extracted_documents.model",
                "required property 'model' is missing or not a non-empty string",
            )
        price_rows = _get_array(
            extracted, "extracted_price_list_rows_json", "extracted_documents"
        )
        stock_rows = _get_array(
            extracted, "extracted_stock_snapshot_rows_json", "extracted_documents"
        )
        policies_rows = _get_array(
            extracted, "extracted_policies_rows_json", "extracted_documents"
        )

        parsed_run_id = parsed.get("load_run_id")
        if not isinstance(parsed_run_id, str) or parsed_run_id == "":
            return _validation_error(
                "parsed_sanctions.load_run_id",
                "required property 'load_run_id' is missing or not a non-empty string",
            )
        list_date_raw = parsed.get("sanctions_list_date_iso")
        if not isinstance(list_date_raw, str) or list_date_raw == "":
            return _validation_error(
                "parsed_sanctions.sanctions_list_date_iso",
                "required property 'sanctions_list_date_iso' is missing or not a non-empty string",
            )
        sanctions_rows = _get_array(
            parsed, "sanctions_watchlist_rows", "parsed_sanctions"
        )

        list_date = _normalize_date(
            list_date_raw, "parsed_sanctions.sanctions_list_date_iso"
        )

        normalized_price_list_rows = [
            _normalize_price_row(row, i)
            for i, row in enumerate(price_rows)
            if not _is_note_row(row)
        ]
        shared_date = _shared_snapshot_date(stock_rows)
        normalized_stock_snapshot_rows = [
            _normalize_stock_row(row, i, shared_date)
            for i, row in enumerate(stock_rows)
            if not _is_note_row(row)
        ]
        normalized_policies_rows = [
            _normalize_policies_row(row, i)
            for i, row in enumerate(policies_rows)
            if not _is_note_row(row) and _field_value_pair(row) is None
        ]
        pairs = [p for p in map(_field_value_pair, policies_rows) if p is not None]
        if pairs:
            normalized_policies_rows.append(_sales_area_row(pairs))
        normalized_sanctions_rows = [
            _normalize_sanctions_row(row, i, list_date)
            for i, row in enumerate(sanctions_rows)
        ]

        data = {
            "normalized_data": {
                "load_run_id": load_run_id,
                "normalized_price_list_rows": normalized_price_list_rows,
                "normalized_stock_snapshot_rows": normalized_stock_snapshot_rows,
                "normalized_policies_rows": normalized_policies_rows,
                "normalized_sanctions_rows": normalized_sanctions_rows,
            }
        }
        return {"status": "success", "data": data, "source": "computed"}
    except _FieldError as exc:
        return _validation_error(exc.field, exc.message)
    except Exception as exc:
        return _error(
            "unexpected_error",
            "unexpected error while normalizing data: " + str(exc),
            repr(exc),
        )
