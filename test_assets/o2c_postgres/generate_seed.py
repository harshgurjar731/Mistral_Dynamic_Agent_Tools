"""Generate 02_seed.sql: synthetic, internally consistent Order to Cash data.

Deterministic (fixed random seed), so the same file comes out every run:

    python generate_seed.py            # writes 02_seed.sql next to this file

What it produces
  * master data: finance entities, plants, customers, addresses, items,
    customer specifications, customer POs, inventory, carriers, routes,
    route segments, rate cards, payment terms, aging buckets;
  * about 14 months of order history (Oct 2025 - Dec 2026) taken through the
    process as far as "now" (2026-12-11 08:00): validation, scheduling,
    consolidation, shipping, customer receipt, invoicing, payment schedules,
    cash receipts, freight invoices, aging and DSO history, events;
  * the scenario records each workflow is run on (see README.md).

All names are fictional. All amounts are USD.
"""

from __future__ import annotations

import calendar
import random
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

RNG = random.Random(20261211)
NOW = datetime(2026, 12, 11, 8, 0)
TODAY = NOW.date()
HISTORY_START = date(2025, 10, 1)
OUT = Path(__file__).with_name("02_seed.sql")

# ----------------------------------------------------------------- helpers


def q(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int,)):
        return str(v)
    if isinstance(v, float):
        return f"{v:.2f}"
    if isinstance(v, datetime):
        return "'" + v.strftime("%Y-%m-%d %H:%M:%S") + "'"
    if isinstance(v, date):
        return "'" + v.isoformat() + "'"
    return "'" + str(v).replace("'", "''") + "'"


TABLES: dict[str, tuple[list[str], list[tuple]]] = {}
ORDER: list[str] = []


def add(table: str, cols: list[str], row: tuple) -> None:
    if table not in TABLES:
        TABLES[table] = (cols, [])
        ORDER.append(table)
    TABLES[table][1].append(row)


def money(x: float) -> float:
    return round(x + 1e-9, 2)


def month_end(d: date) -> date:
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def at(d: date, hour: float) -> datetime:
    return datetime(d.year, d.month, d.day) + timedelta(hours=hour)


def biz_hours(dt: datetime, hours: float) -> datetime:
    return dt + timedelta(hours=hours)


# ------------------------------------------------------------- master data

FINANCE_ENTITIES = [
    # code, name, country, currency, core, tolerance
    ("KPS_US", "Kestrel Power Systems Inc.", "US", "USD", True, 0),
    ("KPS_IN", "Kestrel Power Systems India Pvt Ltd", "IN", "USD", True, 0),
    ("KPS_NL", "Kestrel Power Systems Europe BV", "NL", "USD", True, 0),
    ("KPS_BR", "Kestrel Energia do Brasil Ltda", "BR", "USD", False, 500),
    ("KPS_ZA", "Kestrel Power Systems South Africa (Pty) Ltd", "ZA", "USD", False, 250),
]
for r in FINANCE_ENTITIES:
    add("finance_entities", ["entity_code", "entity_name", "country", "currency",
                             "is_core_processed", "ar_tolerance_amount"], r[:5] + (float(r[5]),))

PLANTS = {
    "PL_COL": ("Columbus genset plant", "plant", "Columbus", "US", "KPS_US", True),
    "DC_MEM": ("Memphis parts distribution centre", "distribution_centre", "Memphis", "US", "KPS_US", True),
    "PL_PUN": ("Pune engine and genset plant", "plant", "Pune", "IN", "KPS_IN", True),
    "DC_RTM": ("Rotterdam European distribution centre", "distribution_centre", "Rotterdam", "NL", "KPS_NL", True),
    "PL_DAY": ("Dayton plant (closed)", "plant", "Dayton", "US", "KPS_US", False),
}
for code, r in PLANTS.items():
    add("plants", ["plant_code", "plant_name", "plant_type", "city", "country",
                   "finance_entity_code", "is_active"], (code,) + r)

TERMS = [
    # code, name, prepay, disc%, disc days, lines[(pct, due_days, dom, months_fwd)]
    ("NET30", "Net 30 days", False, 0, None, [(100, 30, None, None)]),
    ("NET45", "Net 45 days", False, 0, None, [(100, 45, None, None)]),
    ("NET60", "Net 60 days", False, 0, None, [(100, 60, None, None)]),
    ("2_10_NET30", "2% 10 days, net 30", False, 2, 10, [(100, 30, None, None)]),
    ("SPLIT_50_50", "50% at 30 days, 50% at 60 days", False, 0, None,
     [(50, 30, None, None), (50, 60, None, None)]),
    ("EOM_15", "15th of the month after invoice", False, 0, None, [(100, None, 15, 1)]),
    ("PREPAY", "Payment before shipment", True, 0, None, [(100, 0, None, None)]),
]
TERM_BY_CODE = {t[0]: t for t in TERMS}
for code, name, prepay, disc, ddays, lines in TERMS:
    add("payment_terms", ["term_code", "term_name", "is_prepayment", "discount_pct",
                          "discount_due_days"], (code, name, prepay, float(disc), ddays))
    for i, (pct, dd, dom, mf) in enumerate(lines, 1):
        add("payment_term_lines", ["term_code", "line_no", "relative_amount_pct", "due_days",
                                   "due_day_of_month", "due_months_forward"],
            (code, i, float(pct), dd, dom, mf))

# destinations reachable from each origin: city -> (country, km, mode, transit days)
DEST = {
    "PL_COL": {"Chicago": ("US", 570, "road", 2), "Denver": ("US", 1990, "road", 4),
               "Houston": ("US", 1880, "road", 4), "Phoenix": ("US", 2900, "road", 5),
               "Toronto": ("CA", 900, "road", 3), "Monterrey": ("MX", 2600, "road", 6),
               "Memphis": ("US", 920, "road", 2)},
    "DC_MEM": {"Nashville": ("US", 340, "road", 1), "Dallas": ("US", 730, "road", 2),
               "Atlanta": ("US", 620, "road", 2), "Pittsburgh": ("US", 1060, "road", 2)},
    "PL_PUN": {"Mumbai": ("IN", 150, "road", 1), "Bengaluru": ("IN", 840, "road", 3),
               "Nashik": ("IN", 210, "road", 1), "Chennai": ("IN", 1190, "road", 3),
               "Dubai": ("AE", 2000, "sea", 9), "Singapore": ("SG", 3900, "sea", 14),
               "Perth": ("AU", 7500, "sea", 21), "Rotterdam": ("NL", 11000, "sea", 28)},
    "DC_RTM": {"Duisburg": ("DE", 230, "road", 1), "Amsterdam": ("NL", 80, "road", 1),
               "Utrecht": ("NL", 60, "road", 1), "London": ("GB", 370, "road", 3)},
}
PORT = {"PL_PUN": "Nhava Sheva port"}
ARRIVAL_PORT = {"Dubai": "Jebel Ali port", "Singapore": "Singapore port",
                "Perth": "Fremantle port", "Rotterdam": "Rotterdam port"}

ROUTES = {}  # (plant, city) -> route_code
for plant, dests in DEST.items():
    for city, (country, km, mode, days) in dests.items():
        code = f"R_{plant[3:]}_{city[:3].upper()}"
        intl = country != PLANTS[plant][3]
        ROUTES[(plant, city)] = code
        add("routes", ["route_code", "origin_plant_code", "destination_city", "destination_country",
                       "distance_km", "is_international", "transit_days"],
            (code, plant, city, country, km, intl, days))
        if mode == "sea":
            legs = [(PLANTS[plant][2], PORT[plant], 160, "road", False),
                    (PORT[plant], ARRIVAL_PORT[city], km - 200, "sea", False),
                    (ARRIVAL_PORT[city], city, 40, "road", False)]
        else:
            legs = [(PLANTS[plant][2], city, km, "road", True)]  # no detail: one aggregate segment
        for i, (a, b, d, m, agg) in enumerate(legs, 1):
            add("route_segments", ["route_code", "segment_no", "from_location", "to_location",
                                   "distance_km", "transport_mode", "is_aggregate_segment"],
                (code, i, a, b, d, m, agg))

CARRIERS = [
    ("SWFT", "Swiftline Freight", "carrier", 94.5),
    ("RIDG", "Ridgeway Trucking", "carrier", 89.0),
    ("WGRD", "Western Ghats Roadways", "carrier", 91.5),
    ("BLUW", "Bluewater Forwarding", "freight_forwarder", 87.0),
    ("ALTA", "Altair Air Logistics", "freight_forwarder", 96.0),
    ("MERD", "Meridian Logistics Partners", "third_party_logistics", 92.5),
]
for r in CARRIERS:
    add("carriers", ["carrier_code", "carrier_name", "carrier_type", "on_time_rate_pct", "is_active"],
        r + (True,))

FREIGHT_CLASSES = ["50", "70", "85", "100", "150"]
RATE_CARDS = defaultdict(list)  # route_code -> [(carrier, mode, rate_km, rate_kg, min)]
rc_id = 0
for (plant, city), code in ROUTES.items():
    country, km, mode, days = DEST[plant][city]
    if mode == "sea":
        options = [("BLUW", "sea", 0.02, 0.18, 900.0)]
        if city in ("Dubai", "Singapore"):
            options.append(("ALTA", "air", 0.00, 2.40, 1500.0))
    elif plant in ("PL_COL", "DC_MEM"):
        options = [("SWFT", "ftl", 1.85, 0.04, 350.0), ("RIDG", "ltl", 1.20, 0.09, 220.0)]
        if plant == "DC_MEM":
            options.append(("MERD", "parcel", 0.40, 0.55, 45.0))
    elif plant == "PL_PUN":
        options = [("WGRD", "ftl", 0.55, 0.02, 120.0), ("WGRD", "ltl", 0.35, 0.05, 60.0)]
    else:
        options = [("MERD", "ftl", 1.60, 0.05, 300.0), ("MERD", "ltl", 1.10, 0.10, 180.0)]
    for carrier, cmode, rkm, rkg, mn in options:
        rc_id += 1
        fc = RNG.choice(FREIGHT_CLASSES)
        RATE_CARDS[code].append((carrier, cmode, rkm, rkg, mn))
        add("carrier_rate_cards", ["rate_card_id", "carrier_code", "route_code", "carrier_mode",
                                   "freight_class", "rate_per_km", "rate_per_kg", "minimum_charge",
                                   "valid_from", "valid_to"],
            (rc_id, carrier, code, cmode, fc, rkm, rkg, mn, date(2025, 1, 1), date(2027, 12, 31)))

BUCKETS = [("CURRENT", "Not yet due", 0, 0, 1), ("B001_030", "1-30 days", 1, 30, 2),
           ("B031_060", "31-60 days", 31, 60, 3), ("B061_090", "61-90 days", 61, 90, 4),
           ("B091_180", "91-180 days", 91, 180, 5), ("B181_PLUS", "Over 180 days", 181, None, 6)]
for r in BUCKETS:
    add("aging_buckets", ["bucket_code", "bucket_label", "days_from", "days_to", "sort_order"], r)


def bucket_for(days: int) -> str:
    for code, _, lo, hi, _ in BUCKETS:
        if days >= lo and (hi is None or days <= hi):
            return code
    raise ValueError(days)


ITEMS = [
    # item_no, description, category, uom, price, kg, freight class
    ("GEN-20KVA", "Diesel genset 20 kVA, open frame", "genset", "EA", 9800, 640, "85"),
    ("GEN-45KVA", "Diesel genset 45 kVA, silent canopy", "genset", "EA", 16400, 1150, "85"),
    ("GEN-100KVA", "Diesel genset 100 kVA, silent canopy", "genset", "EA", 28900, 1980, "70"),
    ("GEN-250KVA", "Diesel genset 250 kVA, containerised", "genset", "EA", 61500, 3900, "70"),
    ("GEN-7KVA-P", "Portable petrol genset 7 kVA", "genset", "EA", 1850, 95, "100"),
    ("CMP-ALT-45", "Alternator 45 kVA", "component", "EA", 3200, 210, "85"),
    ("CMP-ALT-100", "Alternator 100 kVA", "component", "EA", 5900, 390, "85"),
    ("CMP-RAD-L", "Radiator assembly, large", "component", "EA", 1450, 85, "100"),
    ("CMP-CTRL-7", "Digital genset controller", "component", "EA", 780, 4, "150"),
    ("CMP-ATS-125", "Automatic transfer switch 125 A", "component", "EA", 2100, 38, "100"),
    ("CMP-ENG-4C", "Diesel engine 4-cylinder", "component", "EA", 7400, 420, "70"),
    ("CMP-CANOPY-M", "Acoustic canopy, medium", "component", "EA", 2650, 310, "150"),
    ("KIT-SVC-20", "Service kit for 20-45 kVA gensets", "kit", "KIT", 240, 9, "100"),
    ("KIT-SVC-100", "Service kit for 100-250 kVA gensets", "kit", "KIT", 465, 16, "100"),
    ("KIT-INST-STD", "Installation kit, standard", "kit", "KIT", 690, 42, "100"),
    ("KIT-PARALLEL", "Paralleling kit for two gensets", "kit", "KIT", 3350, 55, "100"),
    ("SP-FLT-FUEL", "Fuel filter", "spare_part", "EA", 18.5, 0.6, "150"),
    ("SP-FLT-OIL", "Oil filter", "spare_part", "EA", 14.0, 0.5, "150"),
    ("SP-FLT-AIR", "Air filter element", "spare_part", "EA", 36.0, 1.2, "150"),
    ("SP-BELT-FAN", "Fan belt", "spare_part", "EA", 22.0, 0.4, "150"),
    ("SP-INJ-4C", "Fuel injector, 4-cylinder engine", "spare_part", "EA", 145.0, 0.7, "150"),
    ("SP-GSK-HEAD", "Cylinder head gasket", "spare_part", "EA", 58.0, 0.9, "150"),
    ("SP-AVR-01", "Automatic voltage regulator", "spare_part", "EA", 265.0, 1.1, "150"),
    ("SP-BAT-12V", "Starter battery 12 V 100 Ah", "spare_part", "EA", 189.0, 26, "100"),
    ("SP-SENS-OP", "Oil pressure sensor", "spare_part", "EA", 41.0, 0.2, "150"),
    ("SP-THERM-82", "Thermostat 82 C", "spare_part", "EA", 27.0, 0.3, "150"),
    ("CMP-ENG-6C", "Diesel engine 6-cylinder (made to order only)", "component", "EA", 12900, 690, "70"),
]
NOT_STOCKED = {"CMP-ENG-6C"}
ITEM = {i[0]: i for i in ITEMS}
for i in ITEMS:
    add("items", ["item_no", "description", "item_category", "uom", "unit_price", "unit_weight_kg",
                  "freight_class", "is_stocked"],
        (i[0], i[1], i[2], i[3], float(i[4]), float(i[5]), i[6], i[0] not in NOT_STOCKED))

CUSTOMERS = [
    # no, system, name, type, country, city, term, credit, active, payer profile
    ("C10001", "erp_order_management", "Harbor Gen Rentals LLC", "dealer", "US", "Chicago", "NET30", 400000, True, "good"),
    ("C10002", "erp_order_management", "Prairie Power Distributors Inc", "distributor", "US", "Denver", "2_10_NET30", 600000, True, "good"),
    ("C10003", "erp_order_management", "Lakeside Equipment Co", "end_customer", "US", "Chicago", "NET45", 250000, True, "average"),
    ("C10004", "erp_order_management", "Sierra Mining Works", "end_customer", "US", "Phoenix", "NET60", 500000, True, "slow"),
    ("C10005", "erp_order_management", "Coastal Telecom Towers Inc", "oem", "US", "Houston", "SPLIT_50_50", 900000, True, "average"),
    ("C10006", "erp_order_management", "Deccan Infra Projects Ltd", "end_customer", "IN", "Bengaluru", "NET45", 350000, True, "slow"),
    ("C10007", "erp_order_management", "Sahyadri Power Dealers", "dealer", "IN", "Mumbai", "NET30", 200000, True, "average"),
    ("C10008", "erp_order_management", "Konkan Agro Processing", "end_customer", "IN", "Nashik", "PREPAY", 60000, True, "good"),
    ("C10009", "erp_order_management", "Gulf Site Services FZE", "distributor", "AE", "Dubai", "NET60", 700000, True, "slow"),
    ("C10010", "erp_order_management", "Rhine Industrial Supply GmbH", "distributor", "DE", "Duisburg", "NET30", 450000, True, "good"),
    ("C10011", "erp_order_management", "Maasstad Energy BV", "oem", "NL", "Amsterdam", "EOM_15", 500000, True, "good"),
    ("C10012", "erp_order_management", "Northern Lights Hospital Group", "end_customer", "CA", "Toronto", "NET45", 300000, True, "average"),
    ("C10013", "erp_order_management", "Monterrey Fabricaciones SA", "oem", "MX", "Monterrey", "SPLIT_50_50", 650000, True, "slow"),
    ("C10014", "erp_order_management", "Thames Event Power Ltd", "dealer", "GB", "London", "2_10_NET30", 250000, True, "good"),
    ("C10015", "erp_order_management", "Lion City Data Centres Pte", "end_customer", "SG", "Singapore", "NET30", 800000, True, "average"),
    ("C10016", "erp_order_management", "Outback Mining Supplies Pty", "distributor", "AU", "Perth", "NET60", 550000, True, "slow"),
    ("C10017", "erp_order_management", "Bayou Rental Fleet LLC", "dealer", "US", "Houston", "NET30", 300000, True, "average"),
    ("C10018", "erp_order_management", "Old Mill Contractors", "end_customer", "US", "Chicago", "NET30", 50000, False, "average"),
    ("C10019", "erp_order_management", "Utrecht Campus Facilities", "end_customer", "NL", "Utrecht", "NET30", 150000, True, "good"),
    ("C10020", "erp_order_management", "Chennai Port Logistics Ltd", "end_customer", "IN", "Chennai", "NET45", 250000, True, "average"),
    ("C10003", "parts_order_management", "Lakeside Marine Services", "end_customer", "US", "Nashville", "NET30", 40000, True, "good"),
    ("C20001", "parts_order_management", "Keystone Parts Depot", "distributor", "US", "Pittsburgh", "NET30", 120000, True, "good"),
    ("C20002", "parts_order_management", "Ganges Spares Trading", "dealer", "IN", "Mumbai", "NET30", 50000, True, "average"),
    ("C20003", "parts_order_management", "Alpine Service Partners GmbH", "dealer", "DE", "Duisburg", "NET45", 80000, True, "average"),
    ("C20004", "parts_order_management", "Redwood Field Service Inc", "end_customer", "US", "Dallas", "2_10_NET30", 60000, True, "good"),
    ("C20005", "parts_order_management", "Atlanta Standby Power", "dealer", "US", "Atlanta", "NET30", 70000, True, "slow"),
]

PLANT_FOR_CITY = {}
for plant, dests in DEST.items():
    for city in dests:
        PLANT_FOR_CITY.setdefault(city, plant)
PARTS_PLANT = {"US": "DC_MEM", "IN": "PL_PUN", "DE": "DC_RTM"}

CUST = {}  # customer_id -> dict
addr_id = 0
for cid, (no, system, name, ctype, country, city, term, credit, active, profile) in enumerate(CUSTOMERS, 1):
    created = date(2021 + cid % 4, 1 + cid % 12, 1 + cid % 27)
    add("customers", ["customer_id", "customer_no", "source_system", "customer_name", "customer_type",
                      "country", "payment_term_code", "credit_limit", "is_active", "created_at"],
        (cid, no, system, name, ctype, country, term, float(credit), active, created))
    is_parts = system == "parts_order_management"
    plant = PARTS_PLANT[country] if is_parts else PLANT_FOR_CITY[city]
    if (plant, city) not in ROUTES:
        plant = PLANT_FOR_CITY[city]
    addr_id += 1
    bill = addr_id
    street = f"{RNG.randint(10, 990)} {RNG.choice(['Industrial', 'Harbour', 'Station', 'Commerce', 'Mill', 'River'])} " \
             f"{RNG.choice(['Road', 'Avenue', 'Way', 'Park', 'Drive'])}"
    two = RNG.random() < 0.35
    add("customer_addresses", ["address_id", "customer_id", "address_line", "city", "country",
                               "is_bill_to", "is_ship_to"],
        (addr_id, cid, street, city, country, True, not two))
    ship = addr_id
    if two:
        addr_id += 1
        ship = addr_id
        add("customer_addresses", ["address_id", "customer_id", "address_line", "city", "country",
                                   "is_bill_to", "is_ship_to"],
            (addr_id, cid, f"Warehouse {RNG.randint(1, 9)}, {RNG.randint(10, 400)} Logistics Park",
             city, country, False, True))
    CUST[cid] = dict(id=cid, no=no, system=system, name=name, type=ctype, country=country, city=city,
                     term=term, active=active, profile=profile, plant=plant, ship_to=ship,
                     parts=is_parts, specs=[], po_open=None)

# customer item specifications
spec_seq = 0
for c in CUST.values():
    if c["parts"]:
        pool = [i for i in ITEMS if i[2] in ("spare_part", "kit")]
        n = 8
    else:
        pool = [i for i in ITEMS if i[2] in ("genset", "component", "kit") and i[0] not in NOT_STOCKED]
        n = 6
    for item in RNG.sample(pool, n):
        spec_seq += 1
        ref = f"{c['no'][-3:]}-{item[0].split('-')[1][:4]}-{RNG.randint(100, 999)}"
        spec = f"SPEC-{item[0]}-{RNG.choice(['A', 'B', 'C'])}{RNG.randint(1, 4)}"
        c["specs"].append((ref, item[0]))
        add("customer_item_specifications", ["customer_id", "customer_item_ref", "item_no",
                                             "specification_code", "spec_status"],
            (c["id"], ref, item[0], spec, "active"))

# customer POs: one open blanket PO per customer, one expired, one cancelled for some
for c in CUST.values():
    po = f"PO-{c['no']}-{RNG.randint(2600, 2699)}"
    c["po_open"] = po
    add("customer_purchase_orders", ["customer_id", "customer_po_no", "po_status", "valid_from",
                                     "valid_to", "po_amount_limit"],
        (c["id"], po, "open", date(2025, 7, 1), date(2027, 6, 30), 2_000_000.0))
    c["po_old"] = f"PO-{c['no']}-{RNG.randint(2400, 2499)}"
    add("customer_purchase_orders", ["customer_id", "customer_po_no", "po_status", "valid_from",
                                     "valid_to", "po_amount_limit"],
        (c["id"], c["po_old"], "closed", date(2024, 1, 1), date(2025, 6, 30), 750_000.0))

# inventory
INV = {}
for plant in ("PL_COL", "DC_MEM", "PL_PUN", "DC_RTM"):
    for item in ITEMS:
        if item[0] in NOT_STOCKED:
            continue
        if plant in ("DC_MEM",) and item[2] in ("genset",):
            continue
        base = {"genset": (6, 40), "component": (10, 80), "kit": (40, 300), "spare_part": (200, 3000)}[item[2]]
        INV[(plant, item[0])] = [RNG.randint(*base), 0]

# ----------------------------------------------------------- order history

TAX = {"US": 0.07, "IN": 0.18, "NL": 0.21, "DE": 0.19, "GB": 0.20, "CA": 0.13, "MX": 0.16,
       "AE": 0.05, "SG": 0.09, "AU": 0.10}
PAYER = {"good": (-3, 4), "average": (2, 22), "slow": (15, 75)}
REVISION_REASONS = ["Raw material delay at plant", "Customer site not ready to receive",
                    "Capacity constraint on assembly line", "Supplier delay on alternator"]

orders = []          # dicts
order_id = 0
seq_so, seq_pt, seq_rp = 100000, 300000, 500000


def new_order(c, odate, kind="standard"):
    global order_id, seq_so, seq_pt, seq_rp
    order_id += 1
    if kind == "replenishment":
        seq_rp += 1
        no = f"RP-{seq_rp}"
    elif c and c["parts"]:
        seq_pt += 1
        no = f"PT-{seq_pt}"
        kind = "parts"
    else:
        seq_so += 1
        no = f"SO-{seq_so}"
    return dict(id=order_id, no=no, type=kind, cust=c, date=odate, lines=[], events=[])


day = HISTORY_START
active_customers = [c for c in CUST.values() if c["active"]]
while day < TODAY:   # today's orders are the scenarios below
    if day.weekday() < 5:
        for _ in range(RNG.choice([0, 1, 1, 1, 2])):
            c = RNG.choice(active_customers)
            o = new_order(c, day)
            orders.append(o)
        if RNG.random() < 0.06:
            o = new_order(None, day, "replenishment")
            orders.append(o)
    day += timedelta(days=1)

# build lines and the order-level lifecycle up to "ready to ship"
for o in orders:
    c = o["cust"]
    if o["type"] == "replenishment":
        o.update(plant="PL_COL" if RNG.random() < 0.6 else "PL_PUN")
        o["dest_plant"] = "DC_MEM" if o["plant"] == "PL_COL" else "DC_RTM"
        o["dest_city"] = PLANTS[o["dest_plant"]][2]
        picks = RNG.sample([i for i in ITEMS if i[2] in ("kit", "component") and i[0] not in NOT_STOCKED], 2)
        o["lines"] = [dict(item=i[0], ref=None, qty=RNG.randint(10, 60), price=float(i[4])) for i in picks]
        o.update(channel="email", po=None, transport_by="company", ship_type="make_to_stock", term=None)
    else:
        o["plant"] = c["plant"]
        o["dest_city"] = c["city"]
        o["dest_plant"] = None
        n = RNG.choice([1, 1, 2, 2, 3, 4])
        for ref, item_no in RNG.sample(c["specs"], min(n, len(c["specs"]))):
            it = ITEM[item_no]
            qty = {"genset": RNG.randint(1, 4), "component": RNG.randint(1, 10),
                   "kit": RNG.randint(2, 25), "spare_part": RNG.randint(10, 250)}[it[2]]
            o["lines"].append(dict(item=item_no, ref=ref, qty=qty, price=float(it[4])))
        o.update(channel=RNG.choice(["edi", "edi", "order_portal", "email"]) if not c["parts"] else "order_portal",
                 po=c["po_open"], transport_by="customer" if RNG.random() < 0.14 else "company",
                 ship_type="customer_order", term=c["term"])
    o["intl"] = DEST[o["plant"]][o["dest_city"]][0] != PLANTS[o["plant"]][3]
    o["route"] = ROUTES[(o["plant"], o["dest_city"])]
    transit = DEST[o["plant"]][o["dest_city"]][3]
    lead = transit + RNG.randint(5, 14)
    o["requested"] = o["date"] + timedelta(days=lead)
    o["received_at"] = at(o["date"], RNG.uniform(7, 17))
    o["entry_at"] = biz_hours(o["received_at"], RNG.uniform(0.3, 6))
    r = RNG.random()
    o["validation"] = "accept" if r < 0.94 or o["type"] == "replenishment" else ("new_specification" if r < 0.97 else "reject")
    if o["validation"] == "reject":
        o["reason"] = RNG.choice(["Customer PO is closed", "Specification not valid for the customer item",
                                  "Order placed on an inactive plant"])
        o["released_at"] = None
    elif o["validation"] == "new_specification":
        o["reason"] = "Customer mapped a specification that is not set up; routed to sales and marketing"
        o["released_at"] = biz_hours(o["entry_at"], RNG.uniform(48, 120))
    else:
        o["reason"] = "Specification, customer PO and plant valid"
        o["released_at"] = biz_hours(o["entry_at"], RNG.uniform(1, 20))
    o["cancelled"] = o["validation"] != "reject" and RNG.random() < 0.02
    if o["released_at"]:
        firm = o["released_at"].date() + timedelta(days=RNG.randint(1, 2))
        o["firm"] = firm
        make_extra = 0
        for ln in o["lines"]:
            ln["promise"] = ln["orig_promise"] = o["requested"]
            ln["reason"] = None
            if RNG.random() < 0.12 and ITEM[ln["item"]][2] in ("genset", "component"):
                ln["make"] = max(1, ln["qty"] // 2)
                make_extra = max(make_extra, 10)
            else:
                ln["make"] = 0
            ln["buy"] = 0
            ln["reserved"] = ln["qty"] - ln["make"]
        revised = RNG.random() < 0.09 or make_extra
        o["ready_at"] = biz_hours(o["released_at"], 24 * (RNG.randint(2, 6) + make_extra) + RNG.uniform(0, 8))
        if revised:
            reason = "Raw material delay at plant" if make_extra else RNG.choice(REVISION_REASONS)
            shift = RNG.randint(3, 12) + make_extra
            for ln in o["lines"]:
                ln["promise"] = ln["orig_promise"] + timedelta(days=shift)
                ln["reason"] = reason
            o["revised"] = (reason, shift)
        else:
            o["revised"] = None
        # promise covers ready + transit
        o["promise"] = max(ln["promise"] for ln in o["lines"])

# ------------------------------------------------------- shipments (consolidated)

shippable = [o for o in orders if o.get("released_at") and not o["cancelled"]]
shippable.sort(key=lambda o: (o["cust"]["id"] if o["cust"] else 0, o["plant"], o["ready_at"]))
shipments = []
sh_id = 0
prev = None
for o in shippable:
    joinable = (prev is not None and prev["orders"][0]["cust"] is o["cust"] and o["cust"] is not None
                and prev["plant"] == o["plant"] and prev["dest_city"] == o["dest_city"]
                and prev["transport_by"] == o["transport_by"] and len(prev["orders"]) < 3
                and abs((o["ready_at"] - prev["ready_at"]).total_seconds()) < 2 * 86400
                and RNG.random() < 0.6)
    if joinable:
        prev["orders"].append(o)
        prev["ready_at"] = max(prev["ready_at"], o["ready_at"])
        o["shipment"] = prev
        continue
    sh_id += 1
    s = dict(id=sh_id, no=f"SH-{700000 + sh_id}", plant=o["plant"], dest_city=o["dest_city"],
             transport_by=o["transport_by"], orders=[o], ready_at=o["ready_at"], intl=o["intl"],
             route=o["route"], dest_plant=o["dest_plant"])
    o["shipment"] = s
    shipments.append(s)
    prev = s

for s in shipments:
    if s["dest_plant"]:
        s["arr"] = "inter_unit_facility"
    elif s["transport_by"] == "customer":
        s["arr"] = "customer_pickup"
    else:
        s["arr"] = "ship_to_customer"
    weight = sum(ITEM[ln["item"]][5] * ln["qty"] for o in s["orders"] for ln in o["lines"])
    s["weight"] = round(weight, 2)
    country, km, mode, transit = DEST[s["plant"]][s["dest_city"]]
    if s["arr"] == "customer_pickup":
        s.update(carrier=None, cmode=None, freight=None, fpo=None, route=None)
        s["depart"] = biz_hours(s["ready_at"], RNG.uniform(4, 40))
        s["deliver"] = s["depart"]
    else:
        opts = RATE_CARDS[s["route"]]
        # rule: pick the cheapest rate for the load
        priced = [(max(mn, km * rkm + weight * rkg), car, cm) for car, cm, rkm, rkg, mn in opts]
        if s["intl"] and RNG.random() < 0.2 and len(priced) > 1:
            priced.sort(key=lambda x: -x[0])   # urgent: the faster, dearer option
        else:
            priced.sort()
        fr, car, cm = priced[0]
        s.update(carrier=car, cmode=cm, freight=money(fr), fpo=f"FPO-{800000 + s['id']}")
        s["depart"] = biz_hours(s["ready_at"], RNG.uniform(2, 30))
        t = transit if cm != "air" else 3
        late = RNG.random() < 0.10
        s["deliver"] = s["depart"] + timedelta(days=t + (RNG.randint(1, 5) if late else RNG.choice([-1, 0, 0, 0])),
                                               hours=RNG.uniform(0, 8))
        s["deliver"] = max(s["deliver"], s["depart"] + timedelta(hours=6))
    s["promise"] = max(o["promise"] for o in s["orders"])
    # a shipment exists in the system once picking starts (3 days before ready to ship)
    s["skip"] = not any(not o["cancelled"] for o in s["orders"]) or not (s["ready_at"] - timedelta(days=3) <= NOW)

# ---------------------------------------------------------- write orders

OCOLS = ["order_id", "order_no", "order_type", "source_channel", "customer_id", "customer_po_no",
         "plant_code", "order_date", "requested_date", "ship_to_address_id", "destination_plant_code",
         "transport_arranged_by", "shipment_type", "is_international", "payment_term_code", "currency",
         "order_status", "validation_outcome", "validation_reason", "manufacturing_started", "version_no",
         "received_at", "entry_completed_at", "released_at", "ready_to_ship_at"]
LCOLS = ["order_id", "line_no", "item_no", "customer_item_ref", "ordered_qty", "unit_price",
         "requested_date", "promise_date", "original_promise_date", "promise_revision_reason", "firm_date",
         "planned_allocation_date", "reserved_qty", "planned_make_qty", "buy_due_qty", "picked_qty",
         "shipped_qty", "line_status"]
ECOLS = ["event_id", "order_id", "shipment_id", "invoice_id", "step", "event_type", "outcome",
         "decided_by", "reason", "event_at"]
EVENTS = []


def event(order=None, shipment=None, invoice=None, step="", etype="milestone", outcome=None,
          by=None, reason=None, when=None):
    if when is None or when > NOW:
        return
    EVENTS.append([order, shipment, invoice, step, etype, outcome, by, reason, when])


invoices = []
inv_seq = 0
done = lambda t: t is not None and t <= NOW  # noqa: E731

for o in orders:
    c = o["cust"]
    s = o.get("shipment")
    status = "received"
    if done(o["entry_at"]):
        status = "received"
    if o["validation"] == "reject" and done(o["entry_at"]):
        status = "rejected"
    elif o["validation"] == "new_specification" and done(o["entry_at"]) and not done(o["released_at"]):
        status = "pending_specification"
    if o.get("released_at") and done(o["released_at"]):
        status = "released"
        if done(at(o["firm"], 10)):
            status = "scheduled"
        if o["cancelled"]:
            status = "cancelled"
    if s and not o["cancelled"] and not s["skip"]:
        status = "in_fulfilment"
        if done(s["depart"]):
            status = "shipped"
        if done(s["deliver"]):
            status = "delivered"
    o["status"] = status
    # an order validated but not yet entered stays "received"
    if not done(o["entry_at"]):
        o["status"] = "received"
    validated = done(o["entry_at"]) and o["validation"] is not None
    add("customer_orders", OCOLS, (
        o["id"], o["no"], o["type"], o["channel"], c["id"] if c else None, o["po"], o["plant"], o["date"],
        o["requested"], c["ship_to"] if c else None, o["dest_plant"], o["transport_by"], o["ship_type"],
        o["intl"], o["term"], "USD", o["status"],
        o["validation"] if validated else None, o["reason"] if validated else None,
        bool(o.get("released_at") and done(at(o["firm"], 10)) and any(ln.get("make") for ln in o["lines"])),
        2 if o["cancelled"] else 1, o["received_at"], o["entry_at"] if done(o["entry_at"]) else None,
        o["released_at"] if done(o.get("released_at")) else None,
        s["ready_at"] if s and done(s["ready_at"]) else None))
    event(o["id"], step="receive_order", outcome="received", by="system", reason=f"Received by {o['channel']}",
          when=o["received_at"])
    event(o["id"], step="enter_order", outcome="entry_complete", by="account_representative", when=o["entry_at"])
    event(o["id"], step="validate_order", etype="decision", outcome=o["validation"], by="account_representative",
          reason=o["reason"], when=biz_hours(o["entry_at"], 0.5))
    if o.get("released_at"):
        event(o["id"], step="load_order_to_plant", outcome="released", by="account_representative",
              when=o["released_at"])
        event(o["id"], step="confirm_delivery_feasibility", outcome="firm_date_set", by="plant_order_planner",
              reason=f"Firm date {o['firm']}", when=at(o["firm"], 10))
        if o["revised"]:
            event(o["id"], step="confirm_delivery_feasibility", etype="exception", outcome="promise_date_revised",
                  by="plant_order_planner", reason=f"{o['revised'][0]}; moved {o['revised'][1]} days",
                  when=at(o["firm"], 11))
        if o["cancelled"]:
            event(o["id"], step="order_change", etype="exception", outcome="cancelled_before_manufacturing",
                  by="account_representative", reason="Customer cancelled before manufacturing started; version 2",
                  when=at(o["firm"], 15))
    for n, ln in enumerate(o["lines"], 1):
        rel = o.get("released_at") and done(o["released_at"])
        sched = rel and done(at(o["firm"], 10))
        picked = s and not o["cancelled"] and not s["skip"] and done(s["ready_at"])
        shipped = s and not o["cancelled"] and done(s["depart"])
        delivered = s and not o["cancelled"] and done(s["deliver"])
        if o["cancelled"] and rel:
            lst = "cancelled"
        elif delivered:
            lst = "delivered"
        elif shipped:
            lst = "shipped"
        elif picked:
            lst = "packed"
        elif sched:
            lst = "reserved"
        elif rel:
            lst = "scheduled"
        else:
            lst = "open"
        ln["status"] = lst
        add("customer_order_lines", LCOLS, (
            o["id"], n, ln["item"], ln["ref"], ln["qty"], ln["price"], o["requested"],
            ln.get("promise") if rel else None, ln.get("orig_promise") if rel else None,
            ln.get("reason") if rel else None, o["firm"] if sched else None,
            o["firm"] + timedelta(days=1) if sched else None,
            ln.get("reserved", 0) if sched else 0, ln.get("make", 0) if sched else 0, 0,
            ln["qty"] if picked else 0, ln["qty"] if shipped else 0, lst))
        ln["no"] = n

# shipments, lines, documents, receipts, returns, errors, freight invoices
SCOLS = ["shipment_id", "shipment_no", "plant_code", "transport_arrangement", "route_code", "carrier_code",
         "carrier_mode", "total_weight_kg", "freight_amount", "freight_po_no", "is_international",
         "compliance_docs_confirmed", "promise_date", "shipment_status", "asn_sent_at", "departed_at",
         "delivered_at"]
doc_id = rcpt_id = ret_id = err_id = 0
for s in shipments:
    live = [o for o in s["orders"] if not o["cancelled"]]
    if s["skip"]:
        continue
    if done(s["deliver"]):
        st = "delivered"
    elif done(s["depart"]):
        st = "in_transit"
    elif done(s["ready_at"]):
        st = "packed"
    else:
        st = "picking"
    asn = None
    if s["arr"] != "customer_pickup":
        asn = s["depart"] + timedelta(hours=RNG.uniform(0.5, 3))
    s["asn"] = asn
    add("shipments", SCOLS, (
        s["id"], s["no"], s["plant"], s["arr"], s["route"], s["carrier"], s["cmode"], s["weight"],
        s["freight"], s["fpo"], s["intl"], s["intl"] and done(s["ready_at"]), s["promise"], st,
        asn if done(asn) else None, s["depart"] if done(s["depart"]) else None,
        s["deliver"] if done(s["deliver"]) else None))
    for o in live:
        for ln in o["lines"]:
            add("shipment_lines", ["shipment_id", "order_id", "line_no", "shipped_qty"],
                (s["id"], o["id"], ln["no"], ln["qty"]))
    docs = [("pick_list", s["ready_at"] - timedelta(hours=20))]
    docs += [("packing_list", s["ready_at"] - timedelta(hours=2)), ("packing_slip", s["ready_at"] - timedelta(hours=2))]
    if s["intl"]:
        docs += [("commercial_invoice", s["ready_at"]), ("certificate_of_origin", s["ready_at"]),
                 ("export_declaration", s["ready_at"])]
    docs.append(("bill_of_lading", s["depart"] - timedelta(hours=1)))
    if asn:
        docs.append(("advance_ship_notice", asn))
    for dtype, when in docs:
        if done(when):
            doc_id += 1
            prefix = {"pick_list": "PK", "packing_list": "PL", "packing_slip": "PS", "bill_of_lading": "BOL",
                      "advance_ship_notice": "ASN", "commercial_invoice": "CI", "certificate_of_origin": "COO",
                      "export_declaration": "EXD"}[dtype]
            add("shipping_documents", ["document_id", "shipment_id", "document_type", "document_no", "created_at"],
                (doc_id, s["id"], dtype, f"{prefix}-{s['no'][3:]}", when))
    first = live[0]["id"]
    if s["intl"]:
        event(first, s["id"], step="load_with_compliance_documents", etype="control", outcome="compliance_documents_confirmed",
              by="warehouse_team", reason="Commercial invoice, certificate of origin and export declaration on board",
              when=s["ready_at"])
    event(first, s["id"], step="determine_transport_arrangement", etype="decision", outcome=s["arr"],
          by="warehouse_team", when=s["depart"] - timedelta(hours=1))
    for o in live:
        event(o["id"], s["id"], step="ship_product", outcome="shipped", by="warehouse_team", when=s["depart"])
    if asn:
        event(first, s["id"], step="send_asn", outcome="asn_sent", by="system", when=asn)
    # customer receipt
    s["returns"] = {}
    if done(s["deliver"]):
        r = RNG.random()
        result = "accepted" if r < 0.93 else ("partial" if r < 0.99 else "rejected")
        rcpt_id += 1
        note = None
        when = s["deliver"] + timedelta(hours=RNG.uniform(0.5, 6))
        if result != "accepted":
            o = live[0]
            ln = o["lines"][0]
            qty = ln["qty"] if result == "rejected" else max(1, ln["qty"] // 3)
            reason = RNG.choice(["failed_inspection", "damaged"])
            note = f"{qty} x {ln['item']} {reason.replace('_', ' ')}"
            ret_id += 1
            add("customer_returns", ["return_id", "order_id", "line_no", "shipment_id", "return_qty",
                                     "return_reason", "created_at"],
                (ret_id, o["id"], ln["no"], s["id"], qty, reason, when + timedelta(hours=2)))
            s["returns"][(o["id"], ln["no"])] = qty
            event(o["id"], s["id"], step="receive_and_verify_by_customer", etype="exception",
                  outcome="customer_rejects_items", by="account_representative", reason=note,
                  when=when + timedelta(hours=2))
            if reason == "damaged":
                err_id += 1
                add("shipment_errors", ["error_id", "shipment_id", "error_type", "claim_amount", "claim_status",
                                        "reported_at"],
                    (err_id, s["id"], "damaged", money(qty * ln["price"]),
                     "settled" if (NOW - when).days > 40 else "open", when + timedelta(hours=3)))
                event(o["id"], s["id"], step="receive_and_verify_by_customer", etype="exception",
                      outcome="shipment_error", by="logistics_planner", reason="Damage claim raised with carrier",
                      when=when + timedelta(hours=3))
        if s["arr"] == "inter_unit_facility":
            by = "warehouse_team"
        else:
            by = "Customer receiving dock"
        add("customer_receipts", ["receipt_id", "shipment_id", "received_at", "acknowledged_by",
                                  "inspection_result", "inspection_note"],
            (rcpt_id, s["id"], when, by, result, note))
        for o in live:
            event(o["id"], s["id"], step="receive_and_verify_by_customer", etype="decision",
                  outcome="accepted" if result == "accepted" else "rejected", by="customer", when=when)
        s["received_at"] = when
    # freight invoice
    if s["carrier"] and done(s["deliver"]):
        fdate = (s["deliver"] + timedelta(days=RNG.randint(3, 10))).date()
        if fdate <= TODAY:
            age = (TODAY - fdate).days
            disputed = any(e[1] == s["id"] and e[5] == "shipment_error" for e in EVENTS)
            stt = "disputed" if disputed and age < 40 else ("settled" if age > 30 else ("matched" if age > 7 else "received"))
            add("freight_invoices", ["freight_invoice_no", "carrier_code", "shipment_id", "invoice_date",
                                     "freight_amount", "compliance_charge", "settlement_status"],
                (f"FI-{s['carrier']}-{s['id']:05d}", s["carrier"], s["id"], fdate, s["freight"],
                 money(85 + s["weight"] * 0.01) if s["intl"] else 0.0, stt))

# invoices (customer orders only) ---------------------------------------
ICOLS = ["invoice_id", "invoice_no", "order_id", "customer_id", "finance_entity_code", "invoice_date", "currency",
         "total_amount", "payment_term_code", "invoice_status", "transferred_to_core_finance_at"]
for o in orders:
    s = o.get("shipment")
    if not s or s.get("skip") or o["cust"] is None or o["cancelled"] or not s.get("received_at"):
        continue
    inv_at = s["received_at"] + timedelta(hours=RNG.uniform(2, 40))
    if not done(inv_at):
        continue
    inv_seq += 1
    c = o["cust"]
    entity = PLANTS[o["plant"]][4]
    lines, n = [], 0
    domestic = not o["intl"]
    for ln in o["lines"]:
        qty = ln["qty"] - s["returns"].get((o["id"], ln["no"]), 0)
        if qty <= 0:
            continue
        n += 1
        amt = money(qty * ln["price"])
        lines.append((n, "item", ln["item"], qty, amt, None))
        rev = n
        if domestic:
            n += 1
            lines.append((n, "tax", None, None, money(amt * TAX[c["country"]]), rev))
    if not lines:
        continue
    if s["arr"] == "ship_to_customer" and s["freight"]:
        share = s["freight"] / len([x for x in s["orders"] if not x["cancelled"]])
        n += 1
        lines.append((n, "freight", None, None, money(share * 1.08), None))
    total = money(sum(x[4] for x in lines))
    inv = dict(id=inv_seq, no=f"INV-{900000 + inv_seq}", order=o, cust=c, entity=entity, date=inv_at.date(),
               total=total, term=c["term"], at=inv_at, lines=lines)
    invoices.append(inv)
    o["status"] = "invoiced"


def traced_invoice(c, lines_spec, delivered: datetime, invoiced: datetime):
    """One complete order -> shipment -> receipt -> invoice chain, invoiced after the
    schedule cut-off, so workflow 2 has an invoice on this customer's payment term."""
    global order_id, seq_so, sh_id, doc_id, rcpt_id, inv_seq
    order_id += 1
    seq_so += 1
    plant, city = c["plant"], c["city"]
    country, km, mode, transit = DEST[plant][city]
    intl = country != PLANTS[plant][3]
    odate = (delivered - timedelta(days=transit + 9)).date()
    received = at(odate, 9.0)
    released = received + timedelta(hours=5)
    ready = delivered - timedelta(days=transit, hours=6)
    depart = ready + timedelta(hours=4)
    add("customer_orders", OCOLS, (
        order_id, f"SO-{seq_so}", "standard", "edi", c["id"], c["po_open"], plant, odate,
        odate + timedelta(days=transit + 10), c["ship_to"], None, "company", "customer_order", intl, c["term"],
        "USD", "invoiced", "accept", "Specification, customer PO and plant valid", False, 1, received,
        received + timedelta(hours=1), released, ready))
    weight, inv_lines, n = 0.0, [], 0
    for k, (ref, item_no, qty) in enumerate(lines_spec, 1):
        it = ITEM[item_no]
        weight += it[5] * qty
        add("customer_order_lines", LCOLS, (
            order_id, k, item_no, ref, qty, float(it[4]), odate + timedelta(days=transit + 10),
            odate + timedelta(days=transit + 10), odate + timedelta(days=transit + 10), None,
            released.date() + timedelta(days=1), released.date() + timedelta(days=2), qty, 0, 0, qty, qty,
            "invoiced"))
        n += 1
        amt = money(qty * float(it[4]))
        inv_lines.append((n, "item", item_no, qty, amt, None))
        if not intl:
            n += 1
            inv_lines.append((n, "tax", None, None, money(amt * TAX[c["country"]]), n - 1))
    carrier, cmode, rkm, rkg, mn = sorted(RATE_CARDS[ROUTES[(plant, city)]],
                                          key=lambda r: max(r[4], km * r[2] + weight * r[3]))[0]
    freight = money(max(mn, km * rkm + weight * rkg))
    n += 1
    inv_lines.append((n, "freight", None, None, money(freight * 1.08), None))
    sh_id += 1
    sno = f"SH-{700000 + sh_id}"
    asn = depart + timedelta(hours=1)
    add("shipments", SCOLS, (
        sh_id, sno, plant, "ship_to_customer", ROUTES[(plant, city)], carrier, cmode, round(weight, 2), freight,
        f"FPO-{800000 + sh_id}", intl, intl, odate + timedelta(days=transit + 10), "delivered", asn, depart,
        delivered))
    for k, (ref, item_no, qty) in enumerate(lines_spec, 1):
        add("shipment_lines", ["shipment_id", "order_id", "line_no", "shipped_qty"], (sh_id, order_id, k, qty))
    for dtype, prefix, when in (("pick_list", "PK", ready - timedelta(hours=20)), ("packing_list", "PL", ready),
                                ("packing_slip", "PS", ready), ("bill_of_lading", "BOL", depart),
                                ("advance_ship_notice", "ASN", asn)):
        doc_id += 1
        add("shipping_documents", ["document_id", "shipment_id", "document_type", "document_no", "created_at"],
            (doc_id, sh_id, dtype, f"{prefix}-{sno[3:]}", when))
    rcpt_id += 1
    add("customer_receipts", ["receipt_id", "shipment_id", "received_at", "acknowledged_by", "inspection_result",
                              "inspection_note"], (rcpt_id, sh_id, delivered + timedelta(hours=1),
                                                   "Customer receiving dock", "accepted", None))
    for step, etype, outcome, by, when in (
            ("receive_order", "milestone", "received", "system", received),
            ("validate_order", "decision", "accept", "account_representative", received + timedelta(hours=2)),
            ("load_order_to_plant", "milestone", "released", "account_representative", released),
            ("determine_transport_arrangement", "decision", "ship_to_customer", "warehouse_team", depart),
            ("ship_product", "milestone", "shipped", "warehouse_team", depart),
            ("send_asn", "milestone", "asn_sent", "system", asn),
            ("receive_and_verify_by_customer", "decision", "accepted", "customer", delivered + timedelta(hours=1))):
        EVENTS.append([order_id, None if step in ("receive_order", "validate_order", "load_order_to_plant")
                       else sh_id, None, step, etype, outcome, by, None, when])
    inv_seq += 1
    inv = dict(id=inv_seq, no=f"INV-{900000 + inv_seq}", order={"id": order_id}, cust=c,
               entity=PLANTS[plant][4], date=invoiced.date(), total=money(sum(x[4] for x in inv_lines)),
               term=c["term"], at=invoiced, lines=inv_lines)
    invoices.append(inv)


for no, when_delivered, when_invoiced in (("C10002", datetime(2026, 12, 8, 14), datetime(2026, 12, 9, 10)),
                                          ("C10005", datetime(2026, 12, 8, 11), datetime(2026, 12, 9, 15)),
                                          ("C10011", datetime(2026, 12, 9, 13), datetime(2026, 12, 10, 9))):
    cust = next(c for c in CUST.values() if c["no"] == no and not c["parts"])
    picks = cust["specs"][:2]
    traced_invoice(cust, [(ref, item, 2 if ITEM[item][2] in ("genset", "component") else 10)
                          for ref, item in picks], when_delivered, when_invoiced)

# fix order status for invoiced orders (rewrite the row)
cols, rows = TABLES["customer_orders"]
inv_orders = {i["order"]["id"] for i in invoices}
for k, row in enumerate(rows):
    if row[0] in inv_orders:
        row = list(row)
        row[16] = "invoiced"
        rows[k] = tuple(row)
cols, rows = TABLES["customer_order_lines"]
for k, row in enumerate(rows):
    if row[0] in inv_orders and row[17] == "delivered":
        row = list(row)
        row[17] = "invoiced"
        rows[k] = tuple(row)
for (oid, lno) in [(r[1], r[2]) for r in TABLES.get("customer_returns", ([], []))[1]]:
    cols, rows = TABLES["customer_order_lines"]
    for k, row in enumerate(rows):
        if row[0] == oid and row[1] == lno:
            row = list(row)
            row[17] = "returned"
            rows[k] = tuple(row)

# payment schedules and cash ---------------------------------------------
SCHEDULE_CUTOFF = date(2026, 12, 9)   # invoices from this date are left for the workflow
PCOLS = ["invoice_id", "instalment_no", "due_date", "instalment_amount", "discount_date", "discount_amount",
         "remaining_amount", "schedule_status"]
RCOLS = ["receipt_no", "customer_id", "receipt_date", "amount", "currency", "remittance_reference",
         "receipt_status", "cleared_date", "unapplied_amount"]
ACOLS = ["receipt_no", "invoice_id", "instalment_no", "applied_amount", "discount_taken", "applied_at"]
rc_seq = 0
applied_by_invoice = defaultdict(list)   # invoice_id -> [(date, amount incl. discount)]
open_schedules = []

for inv in invoices:
    c = inv["cust"]
    term = TERM_BY_CODE[inv["term"]]
    transferred = inv["at"] + timedelta(hours=RNG.uniform(1, 12))
    scheduled = inv["date"] < SCHEDULE_CUTOFF
    inv["status"] = "scheduled" if scheduled else ("transferred" if done(transferred) else "issued")
    inv["transferred"] = transferred if done(transferred) else None
    if not scheduled:
        continue
    _, _, prepay, disc_pct, disc_days, tlines = term
    paid_total = 0.0
    inv["instalments"] = []
    for k, (pct, dd, dom, mf) in enumerate(tlines, 1):
        amount = money(inv["total"] * pct / 100)
        if k == len(tlines):
            amount = money(inv["total"] - sum(x["amount"] for x in inv["instalments"]))
        if dd is not None:
            due = inv["date"] + timedelta(days=dd)
        else:
            nxt = add_months(inv["date"].replace(day=1), mf)
            due = nxt.replace(day=dom)
        ddate = inv["date"] + timedelta(days=disc_days) if disc_days else None
        damt = money(amount * disc_pct / 100) if disc_pct else 0.0
        inst = dict(no=k, due=due, amount=amount, ddate=ddate, damt=damt, remaining=amount)
        inv["instalments"].append(inst)
        # payment behaviour
        lo, hi = PAYER[c["profile"]]
        if prepay:
            pay = inv["date"] - timedelta(days=RNG.randint(3, 8))
        elif disc_days and c["profile"] == "good" and RNG.random() < 0.7:
            pay = inv["date"] + timedelta(days=RNG.randint(4, disc_days))
        else:
            pay = due + timedelta(days=RNG.randint(lo, hi))
        if pay > TODAY - timedelta(days=1):
            continue
        partial = RNG.random() < 0.08
        take_disc = ddate is not None and pay <= ddate
        portions = [0.5, 0.5] if partial else [1.0]
        for p_i, share in enumerate(portions):
            pdate = pay + timedelta(days=21 * p_i)
            if pdate > TODAY - timedelta(days=1):
                break
            rc_seq += 1
            gross = money(inst["remaining"] if share == 1.0 or p_i == len(portions) - 1 else inst["amount"] * share)
            disc = inst["damt"] if take_disc and p_i == 0 and share == 1.0 else 0.0
            cash = money(gross - disc)
            rno = f"RC-{600000 + rc_seq}"
            cleared = pdate + timedelta(days=RNG.randint(1, 3))
            add("cash_receipts", RCOLS, (rno, c["id"], pdate, cash, "USD", inv["no"], "cleared",
                                         cleared if cleared <= TODAY else None, 0.0))
            add("receipt_applications", ACOLS, (rno, inv["id"], k, cash, disc, at(pdate, 15)))
            inst["remaining"] = money(inst["remaining"] - gross)
            applied_by_invoice[inv["id"]].append((pdate, gross))
            paid_total += gross
    for inst in inv["instalments"]:
        if inst["remaining"] < 0.01:
            inst["remaining"] = 0.0
        add("payment_schedules", PCOLS, (inv["id"], inst["no"], inst["due"], inst["amount"], inst["ddate"],
                                         inst["damt"], inst["remaining"], "open" if inst["remaining"] > 0 else "closed"))
        if inst["remaining"] > 0:
            open_schedules.append((inv, inst))
    rem = sum(i["remaining"] for i in inv["instalments"])
    inv["status"] = "paid" if rem == 0 else ("partially_paid" if rem < inv["total"] else "scheduled")

# a few reversed (bounced) receipts in history, never applied
for _ in range(3):
    rc_seq += 1
    c = RNG.choice(active_customers)
    d = date(2026, RNG.randint(3, 10), RNG.randint(1, 28))
    add("cash_receipts", RCOLS, (f"RC-{600000 + rc_seq}", c["id"], d, money(RNG.uniform(2000, 15000)), "USD",
                                 "Cheque returned unpaid", "reversed", None, 0.0))

for inv in invoices:
    add("invoices", ICOLS, (inv["id"], inv["no"], inv["order"]["id"], inv["cust"]["id"], inv["entity"], inv["date"],
                            "USD", inv["total"], inv["term"], inv["status"], inv["transferred"]))
    for ln in inv["lines"]:
        add("invoice_lines", ["invoice_id", "line_no", "line_type", "item_no", "quantity", "amount",
                              "link_to_line_no"], (inv["id"],) + ln)
    event(inv["order"]["id"], invoice=inv["id"], step="invoice", outcome="invoice_issued", by="system", when=inv["at"])
    if inv["transferred"]:
        event(inv["order"]["id"], invoice=inv["id"], step="transfer_invoice_to_core_finance", outcome="transferred",
              by="system", when=inv["transferred"])

# ----------------------------------------- receivables history (aging, DSO)


def open_amount(inv, on: date) -> float:
    if inv["date"] > on:
        return 0.0
    paid = sum(a for d, a in applied_by_invoice[inv["id"]] if d <= on)
    return money(inv["total"] - paid)


periods = []
d = HISTORY_START
while d <= TODAY:
    periods.append((d.strftime("%Y-%m"), d.replace(day=1), month_end(d)))
    d = add_months(d.replace(day=1), 1)

core = [e[0] for e in FINANCE_ENTITIES if e[4]]
billing = {}
for ent in core:
    for per, start, end in periods:
        if end > TODAY:
            continue   # December 2026 is not closed yet
        gross = money(sum(i["total"] for i in invoices if i["entity"] == ent and start <= i["date"] <= end))
        ar = money(sum(open_amount(i, end) for i in invoices if i["entity"] == ent))
        billing[(ent, per)] = (gross, (end - start).days + 1, ar)
        add("gross_billing_by_period", ["entity_code", "period", "period_start", "period_end", "accounting_days",
                                        "gross_billing", "ar_outstanding_at_end"],
            (ent, per, start, end, (end - start).days + 1, gross, ar))


def dso(ent: str, idx: int):
    per = periods[idx][0]
    balance = billing[(ent, per)][2]
    days, counted, k = 0.0, 0, idx
    while balance > 0 and k >= 0 and counted < 12:
        gross, adays, _ = billing[(ent, periods[k][0])]
        counted += 1
        if gross >= balance:
            days += adays * balance / gross if gross else 0
            balance = 0
        else:
            days += adays
            balance -= gross
        k -= 1
    return billing[(ent, per)][2], round(days, 2), counted


# DSO history up to October 2026; November is left for the month-end workflow
for ent in core:
    for idx, (per, start, end) in enumerate(periods):
        if per < "2026-01" or per > "2026-10":
            continue
        ar, days, counted = dso(ent, idx)
        add("dso_snapshots", ["entity_code", "period", "ar_outstanding", "dso_days", "periods_counted_back",
                              "calculated_at"], (ent, per, ar, days, counted, at(end + timedelta(days=2), 9)))

# month-end aging snapshots for September and October 2026
for snap in (date(2026, 9, 30), date(2026, 10, 31)):
    for inv in invoices:
        amt = open_amount(inv, snap)
        if amt <= 0 or "instalments" not in inv:
            continue
        due = min(i["due"] for i in inv["instalments"])
        dpd = max(0, (snap - due).days)
        add("ar_aging_snapshots", ["snapshot_date", "is_month_end", "entity_code", "invoice_id", "customer_id",
                                   "days_past_due", "bucket_code", "open_amount"],
            (snap, True, inv["entity"], inv["id"], inv["cust"]["id"], dpd, bucket_for(dpd), amt))

# non-core submissions: Aug-Oct accepted, November pending (one bucket out of tolerance)
sub_id = 0
for ent, scale in (("KPS_BR", 1.0), ("KPS_ZA", 0.45)):
    tol = next(e[5] for e in FINANCE_ENTITIES if e[0] == ent)
    for per in ("2026-08", "2026-09", "2026-10", "2026-11"):
        y, m = map(int, per.split("-"))
        sub_at = at(month_end(date(y, m, 1)) + timedelta(days=4), 11)
        for code, *_ in BUCKETS:
            ref = money(scale * {"CURRENT": 420000, "B001_030": 185000, "B031_060": 64000, "B061_090": 21000,
                                 "B091_180": 9000, "B181_PLUS": 3500}[code] * RNG.uniform(0.85, 1.15))
            if per == "2026-11" and ent == "KPS_BR" and code == "B031_060":
                entered = money(ref + 1240.00)          # outside the 500 tolerance -> should be blocked
            else:
                entered = money(ref + RNG.uniform(-0.8, 0.8) * tol)
            sub_id += 1
            if per == "2026-11":
                status, why = "pending", None
            else:
                status, why = "accepted", "Within tolerance"
            add("non_core_ar_submissions", ["submission_id", "entity_code", "period", "bucket_code", "entered_amount",
                                            "reference_amount", "submission_status", "status_reason", "submitted_at"],
                (sub_id, ent, per, code, entered, ref, status, why, sub_at))

# ------------------------------------------------------------- scenarios
# Workflow 1: new orders received this morning, one per decision path.

SCEN_DATE = TODAY
cust_by_no = {(c["no"], c["system"]): c for c in CUST.values()}


def scen(no, c, plant, lines, *, po=None, kind="standard", transport="company", ship_type="customer_order",
         dest_plant=None, channel="edi", city=None, hour=6.0):
    global order_id
    order_id += 1
    city = city or (c["city"] if c else PLANTS[dest_plant][2])
    intl = DEST.get(plant, {}).get(city, (PLANTS[plant][3],))[0] != PLANTS[plant][3]
    add("customer_orders", OCOLS, (
        order_id, no, kind, channel, c["id"] if c else None, po if po is not None else (c["po_open"] if c else None),
        plant, SCEN_DATE, SCEN_DATE + timedelta(days=21), c["ship_to"] if c else None, dest_plant, transport,
        ship_type, intl, c["term"] if c else None, "USD", "received", None, None, False, 1,
        at(SCEN_DATE, hour), None, None, None))
    for n, (item, ref, qty) in enumerate(lines, 1):
        add("customer_order_lines", LCOLS, (order_id, n, item, ref, qty, float(ITEM[item][4]),
                                            SCEN_DATE + timedelta(days=21), None, None, None, None, None,
                                            0, 0, 0, 0, 0, "open"))
    EVENTS.append([order_id, None, None, "receive_order", "milestone", "received", "system",
                   f"Received by {channel}", at(SCEN_DATE, hour)])
    return order_id


def spec(c, k=0):
    return c["specs"][k]


c1 = cust_by_no[("C10001", "erp_order_management")]
c9 = cust_by_no[("C10009", "erp_order_management")]
c3 = cust_by_no[("C10003", "erp_order_management")]
c4 = cust_by_no[("C10004", "erp_order_management")]
c17 = cust_by_no[("C10017", "erp_order_management")]
c12 = cust_by_no[("C10012", "erp_order_management")]
c8 = cust_by_no[("C10008", "erp_order_management")]
c20001 = cust_by_no[("C20001", "parts_order_management")]
c2 = cust_by_no[("C10002", "erp_order_management")]

# S3: a customer reference whose specification is pending set-up
add("customer_item_specifications", ["customer_id", "customer_item_ref", "item_no", "specification_code",
                                     "spec_status"],
    (c3["id"], "003-NEWSPEC-450", "GEN-45KVA", "SPEC-GEN-45KVA-X9", "pending_setup"))
# S8: low stock of one item at Columbus, plus a not-stocked item
INV[("PL_COL", "GEN-100KVA")] = [3, 1]

S = {}
S["S01"] = scen("SO-260901", c1, "PL_COL", [(spec(c1, 0)[1], spec(c1, 0)[0], 2), (spec(c1, 1)[1], spec(c1, 1)[0], 4)])
S["S02"] = scen("SO-260902", c9, "PL_PUN", [(spec(c9, 0)[1], spec(c9, 0)[0], 3), (spec(c9, 2)[1], spec(c9, 2)[0], 6)],
                hour=6.2)
S["S03"] = scen("SO-260903", c3, "PL_COL", [("GEN-45KVA", "003-NEWSPEC-450", 2)], channel="order_portal", hour=6.4)
S["S04"] = scen("SO-260904", c4, "PL_COL", [(spec(c4, 0)[1], spec(c4, 0)[0], 1)], po=c4["po_old"], hour=6.6)
S["S05"] = scen("SO-260905", c17, "PL_DAY", [(spec(c17, 0)[1], spec(c17, 0)[0], 2)], city="Houston", hour=6.8)
S["S06"] = scen("SO-260906", c12, "PL_COL", [(spec(c12, 1)[1], spec(c12, 1)[0], 5)], transport="customer", hour=7.0)
S["S07"] = scen("RP-260907", None, "PL_COL", [("KIT-SVC-20", None, 40), ("CMP-CTRL-7", None, 25)],
                kind="replenishment", ship_type="make_to_stock", dest_plant="DC_MEM", channel="email", hour=7.2)
# S08: ensure the customer has the items mapped
for ref, item in (("001-G100-777", "GEN-100KVA"), ("001-E6C-778", "CMP-ENG-6C")):
    add("customer_item_specifications", ["customer_id", "customer_item_ref", "item_no", "specification_code",
                                         "spec_status"], (c1["id"], ref, item, f"SPEC-{item}-A1", "active"))
S["S08"] = scen("SO-260908", c1, "PL_COL", [("GEN-100KVA", "001-G100-777", 6), ("CMP-ENG-6C", "001-E6C-778", 2)],
                hour=7.4)
S["S09"] = scen("SO-260909", c8, "PL_PUN", [(spec(c8, 0)[1], spec(c8, 0)[0], 1)], hour=7.6)
S["S10"] = scen("PT-260910", c20001, "DC_MEM", [(spec(c20001, 0)[1], spec(c20001, 0)[0], 120),
                                                 (spec(c20001, 3)[1], spec(c20001, 3)[0], 60)],
                kind="parts", channel="order_portal", hour=7.8)

# write inventory (after scenario changes)
for (plant, item), (on_hand, reserved) in INV.items():
    add("inventory_on_hand", ["plant_code", "item_no", "on_hand_qty", "reserved_qty"], (plant, item, on_hand, reserved))

# Workflow 2: unapplied receipts that arrived this morning ------------------
wf2 = []
open_by_cust = defaultdict(list)
for inv, inst in open_schedules:
    open_by_cust[inv["cust"]["id"]].append((inv, inst))


def receipt(c, amount, ref, note):
    global rc_seq
    rc_seq += 1
    rno = f"RC-{600000 + rc_seq}"
    add("cash_receipts", RCOLS, (rno, c["id"], TODAY, money(amount), "USD", ref, "remitted", None, money(amount)))
    wf2.append((rno, note))


# exact payment of one open instalment
inv, inst = next((x for x in open_schedules if x[0]["cust"]["profile"] == "average" and x[1]["remaining"] == x[1]["amount"]))
receipt(inv["cust"], inst["remaining"], inv["no"], f"exact payment of {inv['no']} instalment {inst['no']}")
# partial payment
inv2, inst2 = next((x for x in open_schedules if x[0] is not inv and x[1]["remaining"] > 5000))
receipt(inv2["cust"], inst2["remaining"] * 0.6, inv2["no"], f"60% partial payment of {inv2['no']} instalment {inst2['no']}")
# early payment inside the discount window (2% 10 days)
disc_candidates = [x for x in open_schedules if x[1]["ddate"] and x[1]["ddate"] >= TODAY]
if disc_candidates:
    inv3, inst3 = disc_candidates[0]
    receipt(inv3["cust"], inst3["remaining"] - inst3["damt"], inv3["no"],
            f"discounted payment of {inv3['no']} (2% taken, inside discount window to {inst3['ddate']})")
# unidentified remittance
receipt(c2, 4321.00, "Payment ref 88213 - see email", "no invoice reference: needs a person to identify it")

# ----------------------------------------------------------------- events
for i, e in enumerate(sorted(EVENTS, key=lambda e: e[8]), 1):
    add("process_events", ECOLS, tuple([i] + e))

# ------------------------------------------------------------------ write

DEP_ORDER = ["finance_entities", "plants", "payment_terms", "payment_term_lines", "customers", "customer_addresses",
             "items", "customer_item_specifications", "customer_purchase_orders", "inventory_on_hand", "carriers",
             "routes", "route_segments", "carrier_rate_cards", "aging_buckets", "customer_orders",
             "customer_order_lines", "shipments", "shipment_lines", "shipping_documents", "customer_receipts",
             "customer_returns", "shipment_errors", "freight_invoices", "invoices", "invoice_lines",
             "payment_schedules", "cash_receipts", "receipt_applications", "gross_billing_by_period",
             "dso_snapshots", "ar_aging_snapshots", "non_core_ar_submissions", "process_events"]
SERIALS = {"customers": "customer_id", "customer_addresses": "address_id", "carrier_rate_cards": "rate_card_id",
           "customer_orders": "order_id", "shipments": "shipment_id", "shipping_documents": "document_id",
           "customer_receipts": "receipt_id", "customer_returns": "return_id", "shipment_errors": "error_id",
           "invoices": "invoice_id", "non_core_ar_submissions": "submission_id", "process_events": "event_id"}

assert set(DEP_ORDER) == set(TABLES), set(TABLES) ^ set(DEP_ORDER)
out = ["-- Generated by generate_seed.py - do not edit by hand.",
       f"-- Synthetic Order to Cash data as of {NOW:%Y-%m-%d %H:%M}. Fictional names; amounts in USD.",
       "BEGIN;"]
for t in DEP_ORDER:
    cols, rows = TABLES[t]
    out.append(f"\n-- {t}: {len(rows)} rows")
    for k in range(0, len(rows), 200):
        chunk = rows[k:k + 200]
        out.append(f"INSERT INTO {t} ({', '.join(cols)}) VALUES")
        out.append(",\n".join("  (" + ", ".join(q(v) for v in r) + ")" for r in chunk) + ";")
out.append("")
for t, col in SERIALS.items():
    out.append(f"SELECT setval(pg_get_serial_sequence('{t}', '{col}'), (SELECT COALESCE(MAX({col}), 1) FROM {t}));")
out.append("COMMIT;\n")
OUT.write_text("\n".join(out), encoding="utf-8")

print(f"wrote {OUT.name}")
for t in DEP_ORDER:
    print(f"  {t:32s} {len(TABLES[t][1]):6d}")
print("workflow 1 scenario orders:", S)
print("workflow 2 receipts:", wf2)
print("workflow 2 invoices awaiting schedule:",
      [(i["no"], i["term"], str(i["date"]), i["status"]) for i in invoices if i["date"] >= SCHEDULE_CUTOFF])
