# Transform code for step validate_and_build_rows of o2c_load_reference_data.
# Checks the normalized rows and builds the O2C_DB table rows. No model is involved.

# ---- Fixed values from the workflow prompt ----
SALES_ORG, CHANNEL, PLANT, SHIPPING_POINT = "1000", "10", "P100", "CH01"
CURRENCY, SELLER_STATE = "INR", "27"
RULE_CODES = ["DUPLICATE_PO", "COMPLETENESS", "MASTER_DATA", "PRICE_CHECK", "ATP",
              "CREDIT", "ACK_SLA", "TAX", "SANCTIONS", "MAKER_CHECKER"]
RULE_PARAMETERS = {"PRICE_CHECK": "1", "ACK_SLA": "1"}

# ---- Values the tables require but the files and the prompt do not give: PLEASE CONFIRM ----
UOM_NAMES = {"EA": "Each", "SET": "Set", "PAC": "Pack"}
HSN_NAMES = {"8413": "Pumps for liquids",
             "8481": "Taps, cocks, valves and similar appliances",
             "8484": "Gaskets and mechanical seals"}
MASTER_DATA_RULE = ("Master data check", "The customer and its partners exist, and the "
                    "ship-to GSTIN or address matches ERP")
MAILBOXES = [("MB-ORD", "orders@aurevoflow.example", "Customer orders", "Order Desk"),
             ("MB-MD", "masterdata@aurevoflow.example", "Customer master data", "Master Data")]
DOCUMENT_TYPES = [
    ("CSR", "Customer set-up request", "01_Customer_Setup_Requests"),
    ("CIF", "Customer information form", "02_Customer_Information_Forms"),
    ("COI", "Certificate of incorporation", "03_Certificates_of_Incorporation"),
    ("GSTC", "GST registration certificate", "04_GST_Registration_Certificates"),
    ("BANK", "Bank account confirmation letter", "05_Bank_Account_Confirmation_Letters"),
    ("QT", "Quotation", "06_Quotations"),
    ("SA", "Supply agreement", "07_Contracts_Supply_Agreements"),
    ("CLA", "Credit limit approval", "08_Credit_Limit_Approvals"),
    ("PO", "Customer purchase order", "09_Customer_Purchase_Orders"),
    ("EDI", "EDI 850 purchase order", "09_Customer_Purchase_Orders"),
    ("EML", "Email", "09_Customer_Purchase_Orders"),
    ("OC", "Order confirmation", None)]
PRICE_LIST_REFERENCE = "Price list FY2026-27"
POLICY_CODES = {"pricecheck": "PRICE_CHECK", "duplicatepocheck": "DUPLICATE_PO",
                "completeness": "COMPLETENESS", "availabilityatp": "ATP", "creditcheck": "CREDIT",
                "acknowledgementsla": "ACK_SLA", "masterdatachangecontrol": "MAKER_CHECKER",
                "sanctionsscreening": "SANCTIONS", "taxdetermination": "TAX"}

data = variables["step_normalize_formats_output"]["normalized_data"]
prices = data["normalized_price_list_rows"]
stock_file = data["normalized_stock_snapshot_rows"]
policies = data["normalized_policies_rows"]
sanctions = data["normalized_sanctions_rows"]
failures = []


def clean(text):
    return "".join([c for c in str(text).lower() if c.isalnum()])


def column(row, *names):
    """The value of the first column whose heading starts with one of ``names``."""
    for name in names:
        for key, value in row.items():
            if clean(key).startswith(name):
                return value
    return None


def empty(value):
    return value is None or str(value).strip() == ""


def fail(source, index, col, rule, message):
    failures.append({"source": source, "row_index": index, "column": col,
                     "rule": rule, "message": message})


def require(source, index, row, values):
    for name, value in values.items():
        if empty(value):
            fail(source, index, name, "missing_required_value",
                 f"{source} row {index}: '{name}' is missing")


def unique(source, rows, key, rule):
    seen = []
    for index, value in rows:
        if not empty(value) and value in seen:
            fail(source, index, key, rule, f"{source} row {index}: {key} '{value}' appears twice")
        seen.append(value)


def material_group(name):
    words = str(name or "").lower()
    if any([w in words for w in ("kit", "seal", "gasket", "spare")]):
        return "Spares"
    if "pump" in words:
        return "Pumps"
    return "Valves" if "valve" in words else None


def of_kind(rows, kind):
    return [(i, r) for i, r in enumerate(rows) if r.get("row_kind") == kind]


# ---- Rows an earlier step cut off: read from the run's own input ----
# Applies only where a file's text is laid out as "Sheet 'Name':" followed by "a | b | c" lines
# (or is a CSV). Rows that did arrive are kept as they are; only absent ones are added.
request = variables.get("reference_data_load_request") or {}
from_input = {}


def file_text(name):
    return str((request.get(name) or {}).get("content") or "").replace("\r", "")


def as_rows(lines):
    if not lines:
        return []
    return [dict(zip(lines[0], cells)) for cells in lines[1:] if len(cells) == len(lines[0])]


def sheet(name, title):
    lines, inside = [], False
    for line in file_text(name).split("\n"):
        if line.strip().startswith("Sheet '"):
            inside = line.strip() == f"Sheet '{title}':"
        elif inside and line.strip():
            lines.append([cell.strip() for cell in line.split(" | ")])
    return as_rows(lines)


def csv_cells(line):
    cells, quoted = [""], False
    for c in line:
        if c == '"':
            quoted = not quoted
        elif c == "," and not quoted:
            cells.append("")
        else:
            cells[-1] = cells[-1] + c
    return [cell.strip() for cell in cells]


def add_absent(label, rows, kind, key, found):
    have = [r.get(key) for r in rows if r.get("row_kind") == kind]
    new = [{"row_kind": kind, **r} for r in found if r.get(key) and r.get(key) not in have]
    if new:
        from_input[label] = len(new)
    return rows + new


def whole(text):
    return int(text) if str(text).isdigit() else None


stock_file = add_absent("transit times", stock_file, "transit_time", "destination_state_code", [
    {"destination_state_code": r.get("State code"), "Destination state": r.get("Destination state"),
     "transit_days": whole(column(r, "transit")), "Mode": r.get("Mode")}
    for r in sheet("stock_snapshot_file", "Transit_Times")])
policies = add_absent("payment terms", policies, "payment_terms", "terms_key", [
    {"terms_key": r.get("Code"), "terms_description": r.get("Description"),
     "net_days": whole(r.get("Net days")), "standard_flag": column(r, "standard")}
    for r in sheet("policies_file", "Payment_Terms")])
policies = add_absent("policy rules", policies, "policy_rule", "rule_code", [
    {"rule_code": POLICY_CODES.get(clean(r.get("Policy"))), "Policy": r.get("Policy"),
     "rule_text": r.get("Rule")} for r in sheet("policies_file", "Policies")])
area = {clean(r.get("Field")): (str(r.get("Value")).split() or [""])[0]
        for r in sheet("policies_file", "Sales_Area")}
if area and not of_kind(policies, "sales_area"):
    policies = add_absent("sales area", policies, "sales_area", "sales_org", [
        {"sales_org": area.get("salesorganisation"), "shipping_point": area.get("shippingpoint"),
         "distribution_channel": area.get("distributionchannel")}])
listed = as_rows([csv_cells(line) for line in file_text("sanctions_list_file").split("\n") if line.strip()])
entries = {}
for r in listed:
    entries.setdefault(clean(r.get("name") or r.get("party_name")), []).append(r)
for source, title, arrived in (("price_list", "Price_List", prices),
                               ("stock_snapshot", "ATP_Snapshot", of_kind(stock_file, "stock"))):
    ids = [(r[1] if source == "stock_snapshot" else r).get("material_id") for r in arrived]
    for r in sheet(source + "_file", title):
        if r.get("Material") not in ids:
            fail(source, None, "material_id", "row_lost",
                 f"{source}: '{r.get('Material')}' is in the file but did not arrive")
for r in listed:
    if clean(r.get("name") or r.get("party_name")) not in [clean(s.get("party_name")) for s in sanctions]:
        fail("sanctions_list", None, "party_name", "row_lost",
             f"sanctions_list: '{r.get('name') or r.get('party_name')}' is in the file but did not arrive")

# ---- Price list ----
materials, uoms, hsn, records = [], [], {}, []
for i, r in enumerate(prices):
    group = material_group(r.get("material_description"))
    fields = {k: r.get(k) for k in ("material_id", "material_description", "base_uom", "hsn_code",
                                    "gst_rate_percent", "list_price_inr", "price_valid_from",
                                    "price_valid_to")}
    require("price_list", i, r, fields)
    if group is None:
        fail("price_list", i, "material_description", "unknown_material_group",
             f"price_list row {i}: no material group (Pumps, Valves or Spares) fits the description")
    uom, code = r.get("base_uom"), r.get("hsn_code")
    if not empty(uom) and uom not in UOM_NAMES:
        fail("price_list", i, "base_uom", "unknown_unit", f"price_list row {i}: unit '{uom}' has no name")
    if not empty(code) and code not in HSN_NAMES:
        fail("price_list", i, "hsn_code", "unknown_hsn_code",
             f"price_list row {i}: HSN code '{code}' has no description")
    if uom not in uoms:
        uoms.append(uom)
    known = hsn.setdefault(code, {"hsn_code": code, "description": HSN_NAMES.get(code),
                                  "gst_rate_pct": r.get("gst_rate_percent"),
                                  "valid_from": r.get("price_valid_from")})
    if known["gst_rate_pct"] != r.get("gst_rate_percent"):
        fail("price_list", i, "gst_rate_percent", "gst_rate_conflict",
             f"price_list row {i}: HSN code '{code}' has two GST rates")
    materials.append({"material": r.get("material_id"), "description": r.get("material_description"),
                      "material_type": "FERT", "base_uom": uom, "hsn_code": code,
                      "material_group": group})
    for ctype, amount in (("PR00", r.get("list_price_inr")), ("ZCPR", r.get("contract_price_inr"))):
        if ctype == "PR00" or not empty(amount):
            records.append({"condition_record_no": f"CR{len(records) + 1:08d}", "condition_type": ctype,
                            "key_combination": "Material", "sales_org": SALES_ORG,
                            "distribution_channel": CHANNEL, "bp_number": None,
                            "material": r.get("material_id"), "amount": amount, "currency": CURRENCY,
                            "per_quantity": 1, "uom": uom, "valid_from": r.get("price_valid_from"),
                            "valid_to": r.get("price_valid_to"), "source_reference": PRICE_LIST_REFERENCE})
unique("price_list", [(i, r.get("material_id")) for i, r in enumerate(prices)], "material_id",
       "duplicate_material")

# ---- Stock and transit times ----
unit_of = {m["material"]: m["base_uom"] for m in materials}
stock_rows, transit_rows = [], []
for i, r in of_kind(stock_file, "stock"):
    material = r.get("material_id")
    receipts = column(r, "plannedreceipts")
    require("stock_snapshot", i, r, {**{k: r.get(k) for k in (
        "snapshot_date", "material_id", "stock_qty", "reserved_qty", "available_to_promise_qty")},
        "planned_receipts": receipts})
    if not empty(material) and material not in unit_of:
        fail("stock_snapshot", i, "material_id", "unknown_material",
             f"stock_snapshot row {i}: material '{material}' is not in the price list")
    numbers = [r.get("stock_qty"), r.get("reserved_qty"), r.get("available_to_promise_qty")]
    if not any([empty(n) for n in numbers]) and abs(numbers[0] - numbers[1] - numbers[2]) > 0.0005:
        fail("stock_snapshot", i, "available_to_promise_qty", "stock_minus_reserved_mismatch",
             f"stock_snapshot row {i}: {numbers[0]} - {numbers[1]} is not {numbers[2]}")
    stock_rows.append({"snapshot_ts": r.get("snapshot_date"), "plant": PLANT, "material": material,
                       "unrestricted_stock": numbers[0], "reserved_qty": numbers[1],
                       "atp_qty": numbers[2], "uom": column(r, "uom") or unit_of.get(material),
                       "planned_receipts": None if empty(receipts)
                       else float(str(receipts).replace(",", ""))})
for i, r in of_kind(stock_file, "transit_time"):
    row = {"destination_state_code": r.get("destination_state_code"),
           "destination_state": r.get("Destination state") or r.get("destination_state"),
           "transit_days": r.get("transit_days"), "mode": column(r, "mode")}
    require("transit_time", i, r, row)
    transit_rows.append(row)
unique("stock_snapshot", [(i, r.get("material_id")) for i, r in of_kind(stock_file, "stock")],
       "material_id", "duplicate_material")
unique("transit_time", [(i, r.get("destination_state_code"))
                        for i, r in of_kind(stock_file, "transit_time")],
       "destination_state_code", "duplicate_key")

# ---- Policies ----
terms = []
for i, r in of_kind(policies, "payment_terms"):
    standard = column(r, "standard")
    require("payment_terms", i, r, {"terms_key": r.get("terms_key"), "net_days": r.get("net_days"),
                                    "terms_description": r.get("terms_description"),
                                    "standard_flag": standard})
    terms.append({"payment_terms_code": r.get("terms_key"), "description": r.get("terms_description"),
                  "net_days": r.get("net_days"),
                  "standard_flag": str(standard).strip().lower()[:3] in ("yes", "tru")})
unique("payment_terms", [(i, r.get("terms_key")) for i, r in of_kind(policies, "payment_terms")],
       "terms_key", "duplicate_key")
rule_rows = {"MASTER_DATA": {"policy_name": MASTER_DATA_RULE[0], "rule_text": MASTER_DATA_RULE[1]}}
for i, r in of_kind(policies, "policy_rule"):
    require("policy_rule", i, r, {"rule_code": r.get("rule_code"), "rule_text": r.get("rule_text")})
    name = r.get("Policy") or r.get("policy_name") or r.get("rule_code")
    rule_rows[r.get("rule_code")] = {"policy_name": name, "rule_text": r.get("rule_text")}
unique("policy_rule", [(i, r.get("rule_code")) for i, r in of_kind(policies, "policy_rule")],
       "rule_code", "duplicate_key")
for code in RULE_CODES if of_kind(policies, "policy_rule") else []:
    if code not in rule_rows:
        fail("policy_rule", None, "rule_code", "missing_required_value",
             f"policies: no rule text for '{code}'")
expected = {"sales_org": SALES_ORG, "distribution_channel": CHANNEL, "shipping_point": SHIPPING_POINT}
for i, r in of_kind(policies, "sales_area"):
    for name, value in expected.items():
        if str(r.get(name)) != value:
            fail("sales_area", i, name, "sales_area_mismatch",
                 f"sales_area: {name} is '{r.get(name)}', expected '{value}'")

# ---- Sanctions ----
watchlist = []
for i, r in enumerate(sanctions):
    same = entries.get(clean(r.get("party_name"))) or []
    entry = same[0] if len(same) == 1 else {}  # an ambiguous name is never guessed
    r = {**r, **{k: r.get(k) or entry.get(k) for k in ("list_entry_id", "alias", "date_listed")}}
    row = {"list_entry_id": r.get("list_entry_id"), "entry_name": r.get("party_name"),
           "alias": r.get("alias") or None, "country": r.get("country") or None,
           "party_type": r.get("party_type"), "list_name": r.get("list_name"),
           "date_listed": r.get("date_listed") or None, "list_version_date": r.get("list_date")}
    require("sanctions_list", i, r, {k: row[k] for k in (
        "list_entry_id", "entry_name", "party_type", "list_name", "list_version_date")})
    watchlist.append(row)
unique("sanctions_list", [(i, r["list_entry_id"]) for i, r in enumerate(watchlist)],
       "list_entry_id", "duplicate_key")
received = {"price list": materials, "stock": stock_rows, "transit times": transit_rows,
            "payment terms": terms, "policy rules": of_kind(policies, "policy_rule"),
            "sales area": of_kind(policies, "sales_area"), "sanctions list": watchlist}
for name, rows in received.items():
    if not rows:
        fail(name, None, None, "missing_required_value",
             f"no {name} rows arrived from the document-reading step")

# ---- Table rows, in write order ----
master = {
    "erp_uom": [{"uom": u, "description": UOM_NAMES.get(u)} for u in uoms],
    "erp_hsn_gst_rate": list(hsn.values()),
    "erp_material": materials,
    "erp_material_sales": [
        {"material": m["material"], "sales_org": SALES_ORG, "distribution_channel": CHANNEL,
         "sales_uom": m["base_uom"], "delivering_plant": PLANT, "tax_classification": "1",
         "item_category_group": "NORM"} for m in materials],
    "erp_material_plant": [
        {"material": m["material"], "plant": PLANT, "availability_check_group": "02",
         "shipping_point": SHIPPING_POINT, "picking_packing_days": 1} for m in materials],
    "erp_payment_terms": terms,
    "erp_incoterms": [{"incoterms_code": "DAP", "version": "2020",
                       "description": "Delivered at Place"}],
    "erp_condition_type": [
        {"condition_type": t, "description": d, "calculation_type": c, "condition_class": k}
        for t, d, c, k in (("PR00", "List price", "Quantity", "Price"),
                           ("ZCPR", "Customer contract price", "Quantity", "Price"),
                           ("JOIG", "IGST", "Percentage", "Tax"),
                           ("JOCG", "CGST", "Percentage", "Tax"),
                           ("JOSG", "SGST", "Percentage", "Tax"))],
    "erp_condition_record": records,
    "erp_tax_determination": [
        {"rule_id": i, "supply_type": s, "condition_type": t, "rate_pct": p,
         "seller_state_code": SELLER_STATE}
        for i, s, t, p in (("INTRA-CGST", "Intra-state", "JOCG", 9.0),
                           ("INTRA-SGST", "Intra-state", "JOSG", 9.0),
                           ("INTER-IGST", "Inter-state", "JOIG", 18.0))],
}
operating = {
    "dms_document_type": [{"type_code": c, "description": d, "package_folder": f, "retention_years": 8}
                          for c, d, f in DOCUMENT_TYPES],
    "csd_mailbox": [{"mailbox_id": m, "email_address": e, "purpose": p, "owning_team": o}
                    for m, e, p, o in MAILBOXES],
    "atp_stock_snapshot": stock_rows,
    "atp_transit_time": transit_rows,
    "cmp_watchlist_entry": watchlist,
    "oms_policy_rule": [{"rule_code": c, **rule_rows[c], "parameter_value": RULE_PARAMETERS.get(c)}
                        for c in RULE_CODES if c in rule_rows],
}
if failures:
    # Stop the run here, before any database step. The sandbox has no exception classes, so
    # looking up the message in an empty dict is what fails the step and shows the message.
    counts = ", ".join([f"{name} {len(rows)}" for name, rows in received.items()])
    problems = "; ".join([f["message"] for f in failures[:15]])
    {}[f"Reference data has {len(failures)} problem(s): {problems}. Rows received: {counts}. "
       f"Read from the input instead: {from_input or 'none'}."]
output = {"built_row_sets": {"load_run_id": data["load_run_id"], "validation_failures": [],
                             "master_data_row_sets": master, "operating_data_row_sets": operating}}
