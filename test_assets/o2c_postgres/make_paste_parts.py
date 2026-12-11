"""Split 01_schema.sql and 02_seed.sql into paste-sized parts for a web SQL editor
(for example the SQL editor in the Prisma Console's Studio tab).

    python make_paste_parts.py        # writes paste_parts/part_01_schema.sql, part_02 ... part_NN

Each part is ONE statement: a PL/pgSQL DO block. So it runs in editors that
accept only a single statement, and it is all-or-nothing: a part that fails
leaves nothing half-loaded. Run the parts in order. To start again, run
part_01 (it drops and recreates the tables) and then every seed part.

Re-run this script whenever 02_seed.sql or 01_schema.sql is regenerated.
"""

from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).parent
OUT = HERE / "paste_parts"
MAX_PART_BYTES = 200_000     # comfortable size for a browser editor
TAG = "$o2c$"


def statements(sql: str) -> list[str]:
    """Top-level statements of a generated file: each ends with a line ending in ';'.
    Comment lines and BEGIN/COMMIT are dropped (a DO block is its own transaction)."""
    out, cur = [], []
    for line in sql.splitlines():
        s = line.strip()
        if not cur and (not s or s.startswith("--") or s in ("BEGIN;", "COMMIT;")):
            continue
        cur.append(line)
        if s.endswith(";") and not s.startswith("--"):
            out.append("\n".join(cur))
            cur = []
    if cur:
        raise ValueError("unterminated statement at end of file")
    return out


def as_plpgsql(stmt: str) -> str:
    # a bare SELECT has no destination inside PL/pgSQL; setval is called with PERFORM
    head = stmt.lstrip()
    if head.upper().startswith("SELECT SETVAL"):
        return "PERFORM" + head[len("SELECT"):]
    return stmt


def do_block(title: str, body: list[str]) -> str:
    if any(TAG in s for s in body):
        raise ValueError(f"{TAG} appears in the SQL; choose another dollar-quote tag")
    return (f"-- {title}\n"
            f"DO {TAG}\nBEGIN\n" + "\n".join(as_plpgsql(s) for s in body) + f"\nEND\n{TAG};\n")


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for old in OUT.glob("part_*.sql"):
        old.unlink()

    schema = statements((HERE / "01_schema.sql").read_text(encoding="utf-8"))
    (OUT / "part_01_schema.sql").write_text(
        do_block("Part 1: create the 34 tables (drops them first if they exist). Run this first.", schema),
        encoding="utf-8")

    seed = statements((HERE / "02_seed.sql").read_text(encoding="utf-8"))
    parts, cur, size = [], [], 0
    for s in seed:
        n = len(s.encode("utf-8"))
        if cur and size + n > MAX_PART_BYTES:
            parts.append(cur)
            cur, size = [], 0
        cur.append(s)
        size += n
    parts.append(cur)

    total = len(parts) + 1
    for i, body in enumerate(parts, 2):
        tables = sorted({s.split()[2] for s in body if s.lstrip().upper().startswith("INSERT INTO")},
                        key=lambda t: body.index(next(x for x in body if x.split()[2] == t)))
        title = (f"Part {i} of {total}: data for {', '.join(tables) or 'sequences'}. "
                 f"Run after part {i - 1}.")
        (OUT / f"part_{i:02d}_data.sql").write_text(do_block(title, body), encoding="utf-8")

    for p in sorted(OUT.glob("part_*.sql")):
        print(f"  {p.name:24s} {p.stat().st_size:>9,d} bytes")


if __name__ == "__main__":
    main()
