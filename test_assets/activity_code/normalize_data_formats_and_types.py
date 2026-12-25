import datetime
import json
import math
import re

_CURRENCY_RE = re.compile(r"(?i)rs\.?|inr|\u20b9")
_DAY_FIRST_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y")
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def _headings(**fields):
    """Cleaned column heading -> output field."""
    return {h: field for field, listed in fields.items() for h in listed.split()}


_PRICE_HEADINGS = _headings(
    material_id="material materialid",
    material_description="description materialdescription",
    base_uom="baseuom uom",
    hsn_code="hsncode hsn",
    gst_rate_percent="gstratepercent gstrate gst",
    list_price_inr="listpriceinr listprice price",
    contract_price_inr="contractpriceinr contractprice",
    price_valid_from="pricevalidfrom validfrom",
    price_valid_to="pricevalidto validto",
)
_PRICE_PREFIXES = {
    "listprice": "list_price_inr",
    "contractprice": "contract_price_inr",
}
_STOCK_HEADINGS = _headings(
    row_kind="rowkind",
    material_id="material materialid",
    destination_state_code="destinationstatecode state statecode",
    stock_qty="stockqty unrestrictedstock",
    reserved_qty="reservedqty reservedforexistingorders",
    available_to_promise_qty="availabletopromiseqty atp availabletopromise",
    transit_days="transitdays transitcalendardaysincl1daypickingpacking",
    snapshot_date="snapshotdate snapshotist",
)
_POLICY_HEADINGS = _headings(
    row_kind="rowkind",
    terms_key="termskey code",
    terms_description="termsdescription description",
    net_days="netdays",
    rule_code="rulecode",
    rule_text="ruletext rule",
    sales_org="salesorg",
    distribution_channel="distributionchannel",
    shipping_point="shippingpoint",
)
_SANCTIONS_HEADINGS = _headings(
    party_name="partyname name",
    party_type="partytype",
    country="country",
    list_name="listname list",
    remarks="remarks",
    list_date="listdate",
)

# Specification rule B: the rule code of each policy named in the "Policy" column.
_POLICY_RULE_CODES = {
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
# Specification rule D: the "Field | Value" rows that make up the sales area.
_SALES_AREA_FIELDS = {
    "salesorganisation": "sales_org",
    "distributionchannel": "distribution_channel",
    "shippingpoint": "shipping_point",
}

_DATE_FIELDS = {"price_valid_from", "price_valid_to", "snapshot_date", "list_date"}
_PRICE_FIELDS = {"list_price_inr", "contract_price_inr"}
_QTY_FIELDS = set(
    "stock_qty reserved_qty available_to_promise_qty transit_days net_days".split()
)
_CODE_FIELDS = set(
    "material_id hsn_code destination_state_code sales_org distribution_channel "
    "shipping_point terms_key rule_code".split()
)
_TEXT_FIELDS = set(
    "material_description base_uom terms_description rule_text party_name list_name".split()
)


class _FieldError(Exception):
    def __init__(self, field, message):
        super().__init__(field + ": " + message)


def _error(error_type, message, detail):
    return {
        "status": "error",
        "error_type": error_type,
        "message": message,
        "detail": detail,
    }


def _blank(value):
    return value is None or (isinstance(value, str) and value.strip() == "")


def _clean(heading):
    return re.sub(r"[^a-z0-9]", "", heading.lower())


def _rename(row, headings, prefixes=None):
    out = {}
    for key, value in row.items():
        if not isinstance(key, str):
            continue
        clean = _clean(key)
        name = headings.get(clean)
        for prefix, field in (prefixes or {}).items():
            if name is None and clean.startswith(prefix):
                name = field
        out.setdefault(name or key, value)
    return out


def _decode(value, kind, field):
    """``value`` as a dict or list, given as such or as a JSON string."""
    noun = "an object" if kind is dict else "an array"
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise _FieldError(field, f"expected {noun}; the string is not valid JSON")
    if not isinstance(value, kind):
        raise _FieldError(field, f"expected {noun}, got {type(value).__name__}")
    return value


def _required(container, key, prefix):
    value = container.get(key)
    if value is None:
        raise _FieldError(f"{prefix}{key}", f"required '{key}' is missing or null")
    return value


def _required_text(container, key, prefix):
    value = container.get(key)
    if not isinstance(value, str) or value == "":
        raise _FieldError(
            prefix + key,
            f"required property '{key}' is missing or not a non-empty string",
        )
    return value


def _rows(container, key, prefix):
    """(where, row) for every row of a required array."""
    field = prefix + key
    rows = _decode(_required(container, key, prefix), list, field)
    where = [f"{field}[{i}]" for i in range(len(rows))]
    return [(w, _decode(row, dict, w)) for w, row in zip(where, rows)]


def _number(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise _FieldError(field, f"expected a number, got {type(value).__name__}")
    text = value
    if isinstance(value, str):
        text = re.sub(r"[,\s]", "", _CURRENCY_RE.sub("", value))
    try:
        number = float(text)
    except (OverflowError, ValueError):
        raise _FieldError(field, f"expected a number, got {value!r}")
    if not math.isfinite(number):
        raise _FieldError(field, f"expected a finite number, got {value!r}")
    return round(number, 2)


def _date(value, field):
    """YYYY-MM-DD; text in any other form is returned as it is."""
    if not isinstance(value, str):
        raise _FieldError(field, f"expected a date string, got {type(value).__name__}")
    text = value.strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        return text
    for fmt in _DAY_FIRST_FORMATS:
        try:
            return datetime.datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    match = re.match(r"^(\d{1,2})-([A-Za-z]{3})-(\d{4})$", text)
    if match and match.group(2).lower() in _MONTHS:
        month = _MONTHS.index(match.group(2).lower()) + 1
        try:
            return datetime.date(
                int(match.group(3)), month, int(match.group(1))
            ).isoformat()
        except ValueError:
            return value
    return value


def _code(value, field):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise _FieldError(field, f"expected a code as text, got {value!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise _FieldError(field, f"expected a code as text, got {value!r}")
    return str(value)


def _convert(key, value, field):
    if key in _DATE_FIELDS:
        return _date(value, field)
    if key == "gst_rate_percent":
        return _number(value.replace("%", "") if isinstance(value, str) else value, field)
    if key in _PRICE_FIELDS:
        return _number(value, field)
    if key in _QTY_FIELDS:
        number = _number(value, field)
        return int(number) if number.is_integer() else number
    if key in _CODE_FIELDS:
        return _code(value, field)
    if key in _TEXT_FIELDS and not isinstance(value, str):
        raise _FieldError(field, f"expected a string, got {type(value).__name__}")
    return value


def _convert_row(mapped, where):
    """Typed copy of a row. An empty date or number is left out; so is a null."""
    out = {}
    typed = _DATE_FIELDS | _PRICE_FIELDS | _QTY_FIELDS | {"gst_rate_percent"}
    for key, value in mapped.items():
        if value is None or key == "row_kind" or (key in typed and _blank(value)):
            continue
        out[key] = _convert(key, value, f"{where}.{key}")
    return out


def _row_kind(mapped, where, allowed, inferred):
    kind = mapped.get("row_kind")
    if _blank(kind):
        return inferred
    if isinstance(kind, str) and kind.strip().lower() in allowed:
        return kind.strip().lower()
    raise _FieldError(
        where + ".row_kind", f"expected one of {', '.join(allowed)}, got {kind!r}"
    )


def _price_row(where, row):
    out = _convert_row(_rename(row, _PRICE_HEADINGS, _PRICE_PREFIXES), where)
    for names, kinds, noun in (
        (("material_id", "material_description", "base_uom", "hsn_code"), str, "string"),
        (("gst_rate_percent", "list_price_inr"), float, "number"),
    ):
        for name in names:
            if not isinstance(out.get(name), kinds):
                raise _FieldError(
                    f"{where}.{name}",
                    f"required property '{name}' is missing or not a {noun} after normalization",
                )
    return out


def _stock_rows(rows):
    out = []
    for where, row in rows:
        mapped = _rename(row, _STOCK_HEADINGS)
        inferred = (
            "stock" if isinstance(mapped.get("material_id"), str) else "transit_time"
        )
        kind = _row_kind(mapped, where, ("stock", "transit_time"), inferred)
        out.append({"row_kind": kind, **_convert_row(mapped, where)})

    # Specification rule C: a transit-time row has no snapshot column of its own.
    dates = {r.get("snapshot_date") for r in out if r["row_kind"] == "stock"}
    stock_date = dates.pop() if len(dates) == 1 else None
    for (where, row), item in zip(rows, out):
        if (
            item["row_kind"] == "transit_time"
            and stock_date
            and item.get("destination_state_code")
            and "transit_days" in item
        ):
            item.setdefault("snapshot_date", stock_date)
        if "snapshot_date" not in item:
            received = "; ".join(f"{k}={v!r}"[:110] for k, v in list(row.items())[:12])
            raise _FieldError(
                where + ".snapshot_date",
                "required property 'snapshot_date' is missing or not a string after "
                "normalization. The row arrived with: " + (received or "no columns"),
            )
    return out


def _policy_row(where, row):
    mapped = _rename(row, _POLICY_HEADINGS)
    policy = {_clean(k): v for k, v in row.items()}.get("policy")
    if mapped.get("rule_code") is None and isinstance(policy, str):
        mapped["rule_code"] = _POLICY_RULE_CODES.get(_clean(policy))
    present = {key for key, value in mapped.items() if value is not None}
    if present & {"terms_key", "terms_description", "net_days"}:
        inferred = "payment_terms"
    elif present & {"rule_code", "rule_text"}:
        inferred = "policy_rule"
    elif present & {"sales_org", "distribution_channel", "shipping_point"}:
        inferred = "sales_area"
    else:
        inferred = "policy_rule"
    kinds = ("payment_terms", "policy_rule", "sales_area")
    return {
        "row_kind": _row_kind(mapped, where, kinds, inferred),
        **_convert_row(mapped, where),
    }


def _policy_rows(rows):
    out, sales_area = [], {}
    for where, row in rows:
        cells = {_clean(k): v for k, v in row.items() if _clean(k) != "rowkind"}
        if set(cells) != {"field", "value"}:
            out.append(_policy_row(where, row))
            continue
        name, value = cells["field"], cells["value"]
        if _blank(name) or _blank(value):
            continue
        field = _SALES_AREA_FIELDS.get(_clean(str(name)))
        sales_area[field or str(name)] = str(value).split()[0] if field else value
    if sales_area:
        out.append({"row_kind": "sales_area", **sales_area})
    return out


def _sanctions_row(where, row, list_date):
    out = _convert_row(_rename(row, _SANCTIONS_HEADINGS), where)
    for name in ("party_name", "party_type", "list_name"):
        if name not in out:
            raise _FieldError(
                f"{where}.{name}",
                f"required property '{name}' is missing after normalization",
            )
    return {**out, "list_date": list_date}


def run(**kwargs) -> dict:
    """Normalize extracted document rows and parsed sanctions rows into the typed normalized_data record holding the four normalized row arrays."""
    try:
        docs = _decode(
            _required(kwargs, "extracted_documents", ""), dict, "extracted_documents"
        )
        parsed = _decode(
            _required(kwargs, "parsed_sanctions", ""), dict, "parsed_sanctions"
        )
        in_docs, in_parsed = "extracted_documents.", "parsed_sanctions."
        load_run_id = _required_text(docs, "load_run_id", in_docs)
        _required_text(docs, "model", in_docs)
        _required_text(parsed, "load_run_id", in_parsed)
        list_date = _date(
            _required_text(parsed, "sanctions_list_date_iso", in_parsed),
            in_parsed + "sanctions_list_date_iso",
        )
        prices = _rows(docs, "extracted_price_list_rows_json", in_docs)
        stock = _rows(docs, "extracted_stock_snapshot_rows_json", in_docs)
        policies = _rows(docs, "extracted_policies_rows_json", in_docs)
        sanctions = _rows(parsed, "sanctions_watchlist_rows", in_parsed)
        data = {
            "load_run_id": load_run_id,
            "normalized_price_list_rows": [_price_row(w, r) for w, r in prices],
            "normalized_stock_snapshot_rows": _stock_rows(stock),
            "normalized_policies_rows": _policy_rows(policies),
            "normalized_sanctions_rows": [
                _sanctions_row(w, r, list_date) for w, r in sanctions
            ],
        }
        return {
            "status": "success",
            "data": {"normalized_data": data},
            "source": "computed",
        }
    except _FieldError as exc:
        return _error("validation_error", str(exc), str(exc))
    except Exception as exc:
        message = "unexpected error while normalizing data: " + str(exc)
        return _error("unexpected_error", message, repr(exc))
