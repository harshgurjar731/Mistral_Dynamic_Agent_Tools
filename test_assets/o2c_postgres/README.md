# Order to Cash demo database (PostgreSQL)

A PostgreSQL database for the three Order to Cash workflows framed from the
`o2c_deliver_outbound_v0_1` process knowledge. It stands in for the systems
the process names: ERP order management, the parts order management system,
the core finance ERP and the enterprise data warehouse.

| File | What it is |
|---|---|
| `01_schema.sql` | 34 tables, all in schema `public`. Re-runnable: it drops and recreates its own tables. |
| `02_seed.sql` | Synthetic data: about 14 months of history (Oct 2025 to 11 Dec 2026, 08:00) plus the scenario records below. |
| `generate_seed.py` | Writes `02_seed.sql`. Deterministic: every run writes the same file. |
| `paste_parts/` | The same schema and data in 8 paste-sized parts for a web SQL editor (method C below). |
| `make_paste_parts.py` | Rebuilds `paste_parts/` from `01_schema.sql` and `02_seed.sql`. |

All names are fictional, all amounts are in USD, and "now" in the data is 2026-12-11 08:00.

- **Database:** `o2c_manufacturing`
- **Schema:** `public`

## Load it

You need PostgreSQL 13 or later. The easiest way, including for a hosted database such as Prisma Postgres, is method D: upload the two files on the Composer's Databases page. Methods A and B run from the repository root.

### A. Local PostgreSQL (psql on PATH), PowerShell

```powershell
$env:PGHOST = "localhost"; $env:PGPORT = "5432"; $env:PGUSER = "postgres"
$env:PGPASSWORD = "<postgres password>"

psql -d postgres -c "CREATE DATABASE o2c_manufacturing;"
psql -d o2c_manufacturing -v ON_ERROR_STOP=1 -f test_assets/o2c_postgres/01_schema.sql
psql -d o2c_manufacturing -v ON_ERROR_STOP=1 -f test_assets/o2c_postgres/02_seed.sql

# a login for the Composer (read-write: the workflows update orders and post schedules)
psql -d o2c_manufacturing -v ON_ERROR_STOP=1 -c "CREATE ROLE o2c_app LOGIN PASSWORD '<choose a password>';"
psql -d o2c_manufacturing -v ON_ERROR_STOP=1 -c "GRANT USAGE ON SCHEMA public TO o2c_app; GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO o2c_app; GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO o2c_app;"
```

Bash is the same, with `export PGHOST=localhost` and so on.

### B. Docker, PowerShell

```powershell
docker run -d --name o2c-postgres -e POSTGRES_PASSWORD=<postgres password> -e POSTGRES_DB=o2c_manufacturing -p 5432:5432 postgres:16
docker cp test_assets/o2c_postgres/01_schema.sql o2c-postgres:/tmp/01_schema.sql
docker cp test_assets/o2c_postgres/02_seed.sql   o2c-postgres:/tmp/02_seed.sql
docker exec o2c-postgres psql -U postgres -d o2c_manufacturing -v ON_ERROR_STOP=1 -f /tmp/01_schema.sql
docker exec o2c-postgres psql -U postgres -d o2c_manufacturing -v ON_ERROR_STOP=1 -f /tmp/02_seed.sql
docker exec o2c-postgres psql -U postgres -d o2c_manufacturing -c "CREATE ROLE o2c_app LOGIN PASSWORD '<choose a password>'; GRANT USAGE ON SCHEMA public TO o2c_app; GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO o2c_app; GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO o2c_app;"
```

### C. Paste into a web SQL editor (for example the Prisma Console's Studio tab)

Use this when you can't run psql, e.g. on a hosted database:

1. Open each file in `paste_parts/` in order: `part_01_schema.sql`, then `part_02_data.sql` to `part_08_data.sql`.
2. Copy the whole file, paste it into the editor, and run it.

Each part is one statement (a `DO` block), so it works in editors that take a single statement. Each part is also all-or-nothing. If a part fails, run `part_01_schema.sql` again, which resets the tables, then every data part from the start.

On a hosted service, use a new, empty database: part 1 drops any tables with these names. Skip the `CREATE DATABASE` and `CREATE ROLE` steps; Prisma Postgres does not allow custom roles.

After regenerating the seed, rebuild the parts with `python test_assets/o2c_postgres/make_paste_parts.py`.

### D. Upload on the Composer's Databases page

1. Connect the database first (see "Connect the Composer" below), with **Access: Read and write**. For Prisma Postgres, paste the direct connection string (`postgres://…@db.prisma.io:5432/postgres?sslmode=require`) as the URL. Use a new, empty database: the schema drops any tables with these names.
2. Under **Run SQL**, choose **Upload .sql files** and drop `01_schema.sql` and `02_seed.sql`. They run in name order.
3. Optionally tick **Test run** first: it runs everything and then undoes it.
4. Click **Run**, then confirm the `DROP TABLE IF EXISTS` it lists. The two files run as one transaction (145 statements, 11,769 rows, a few seconds); if anything fails, nothing is kept. The tables list then shows 34 tables.

You need the "Run SQL on connected databases" permission (the Builder and Maintainer roles have it). The `CREATE DATABASE` and `CREATE ROLE` steps of method A are not needed: the connection already names the database.

### Check it loaded

```powershell
psql -d o2c_manufacturing -c "SELECT order_status, count(*) FROM customer_orders GROUP BY 1 ORDER BY 2 DESC;"
```

Expected: invoiced 305, delivered 20, rejected 11, received 10, cancelled 5, shipped 2, in_fulfilment 1.

### Reset

Run `01_schema.sql` and then `02_seed.sql` again. The schema file drops its own tables first.

To change the data, edit `generate_seed.py`, run `python test_assets/o2c_postgres/generate_seed.py`, and reload.

### Connect the Composer

On the **Databases** page, add a PostgreSQL connection:

- **Host / port:** `localhost:5432`
- **Database:** `o2c_manufacturing`
- **User:** `o2c_app`
- **Schema:** `public`
- **Access:** read-write

When the planner asks how each system in the workflow prompt is reached, pick this connection for all four.

## Tables

| Area | Tables |
|---|---|
| Master data | `finance_entities`, `plants`, `customers`, `customer_addresses`, `items`, `customer_item_specifications`, `customer_purchase_orders`, `inventory_on_hand`, `carriers`, `routes`, `route_segments`, `carrier_rate_cards`, `payment_terms`, `payment_term_lines`, `aging_buckets` |
| Order to ship (workflow 1) | `customer_orders`, `customer_order_lines`, `shipments`, `shipment_lines`, `shipping_documents`, `customer_receipts`, `customer_returns`, `shipment_errors`, `freight_invoices`, `invoices`, `invoice_lines` |
| Invoice to cash (workflow 2) | `invoices`, `payment_schedules`, `cash_receipts`, `receipt_applications` |
| Month-end receivables (workflow 3) | `gross_billing_by_period`, `ar_aging_snapshots`, `dso_snapshots`, `non_core_ar_submissions` |
| Audit | `process_events`: every milestone, decision, exception and control, with who and why |

The rules from the process knowledge are enforced as constraints where they can be:
- customer key = customer number + source system
- order key = order number + order type
- an address must be bill-to or ship-to
- a changed promise date needs a revision reason
- a tax invoice line must link to its revenue line, and a freight line must not

## Scenarios

### Workflow 1: orders received on 2026-12-11 between 06:00 and 07:50

All ten have `order_status = 'received'`.

| Order | Customer | What it exercises | Expected path |
|---|---|---|---|
| SO-260901 | C10001 Harbor Gen Rentals | Clean domestic order, stock available | Accept, ship to customer |
| SO-260902 | C10009 Gulf Site Services (Dubai) | International, Pune by sea | Accept; compliance documents required before loading |
| SO-260903 | C10003 Lakeside Equipment | Customer ref `003-NEWSPEC-450` has `spec_status = pending_setup` | New specification, routed to sales and marketing |
| SO-260904 | C10004 Sierra Mining Works | Customer PO is closed (valid to 2025-06-30) | Reject |
| SO-260905 | C10017 Bayou Rental Fleet | Plant `PL_DAY` is inactive | Reject |
| SO-260906 | C10012 Northern Lights Hospital (Toronto) | `transport_arranged_by = customer` | Accept, customer pickup |
| RP-260907 | none (Columbus to Memphis DC) | Replenishment, `shipment_type = make_to_stock` | Inter-unit facility shipment |
| SO-260908 | C10001 Harbor Gen Rentals | 6 x GEN-100KVA with only 2 available; CMP-ENG-6C not stocked | Reserve 2, plan make 4; buy or make 2 engines |
| SO-260909 | C10008 Konkan Agro Processing | Payment term PREPAY | Hold the shipment until payment is received |
| PT-260910 | C20001 Keystone Parts Depot | Parts order from the parts system | Accept, ship from the Memphis DC |

### Workflow 2: invoices awaiting a payment schedule

None of these has rows in `payment_schedules` yet.

| Invoice | Term | Invoice date | Expected schedule |
|---|---|---|---|
| INV-900305 | 2_10_NET30 | 2026-12-09 | One instalment due 2027-01-08; 2% discount if paid by 2026-12-19 |
| INV-900306 | SPLIT_50_50 | 2026-12-09 | 50% due 2027-01-08, 50% due 2027-02-07 |
| INV-900307 | EOM_15 | 2026-12-10 | One instalment due 2027-01-15 |

### Workflow 2: cash receipts to apply

These arrived today with `receipt_status = 'remitted'` and are not yet applied.

| Receipt | What it is |
|---|---|
| RC-600313 | Exact payment of INV-900249, instalment 2 |
| RC-600314 | 60% part-payment of INV-900228, instalment 1; the instalment stays open |
| RC-600315 | INV-900300 paid less 2% inside its discount window (to 2026-12-13); the discount applies |
| RC-600316 | No invoice reference ("Payment ref 88213 - see email"); a person must identify it |

### Workflow 3: November 2026 month-end

- `gross_billing_by_period` has November for KPS_US, KPS_IN and KPS_NL. `dso_snapshots` stops at 2026-10, so November is to be calculated.
- There is no November row in `ar_aging_snapshots`. September and October are kept as month-end snapshots.
- `non_core_ar_submissions` for 2026-11 are all `pending`. KPS_BR bucket B031_060 is 1,240.00 off its reference against a tolerance of 500, so it should be blocked. Every other bucket is within tolerance.
