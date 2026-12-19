"""ETL: data/sales.xlsx  ->  data/sales.db (SQLite).

Run once (locally, and again at deploy time):  python etl.py

Design notes
- Reading a 300K-row .xlsx takes ~30s, so it is done once here, never while serving requests.
- Rows are STREAMED (openpyxl read-only mode) and inserted in batches, so peak memory stays
  around 100 MB. That matters on small free hosting plans (512 MB RAM).
- Derived columns (date, hour, line revenue) are stored so every dashboard query is a plain GROUP BY.
"""
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).parent
SRC = ROOT / "data" / "sales.xlsx"
DB = ROOT / "data" / "sales.db"

REQUIRED = ["BillNo", "Outlet_Name", "Order_Datetime", "Group", "Order_Type",
            "Item", "Price", "Quantity", "Settlement", "Brand"]

SCHEMA = """
CREATE TABLE sales (
    bill_no    INTEGER NOT NULL,
    outlet     TEXT    NOT NULL,
    brand      TEXT    NOT NULL,
    order_dt   TEXT    NOT NULL,   -- 'YYYY-MM-DD HH:MM:SS'
    order_date TEXT    NOT NULL,   -- 'YYYY-MM-DD' (sorts correctly as text)
    order_hour INTEGER NOT NULL,
    grp        TEXT    NOT NULL,   -- menu category ("Group" is a reserved word in SQL)
    item       TEXT    NOT NULL,
    order_type TEXT    NOT NULL,
    settlement TEXT    NOT NULL,
    price      REAL    NOT NULL,
    quantity   INTEGER NOT NULL,
    revenue    REAL    NOT NULL    -- price * quantity
)"""


def parse_dt(v):
    """Excel normally gives real datetimes; if it is text, it is DD-MM-YYYY HH:MM:SS (day first!)."""
    if isinstance(v, datetime):
        return v
    return datetime.strptime(str(v).strip(), "%d-%m-%Y %H:%M:%S")


def clean(row, idx):
    """Return a tuple for one valid row, or None if the row is unusable."""
    try:
        bill = int(row[idx["BillNo"]])
        dt = parse_dt(row[idx["Order_Datetime"]])
        price = float(row[idx["Price"]])
        qty = int(row[idx["Quantity"]])
    except (TypeError, ValueError):
        return None
    if qty <= 0 or price < 0:
        return None
    t = lambda c: str(row[idx[c]]).strip()
    return (bill, t("Outlet_Name"), t("Brand"), dt.strftime("%Y-%m-%d %H:%M:%S"), dt.strftime("%Y-%m-%d"),
            dt.hour, t("Group"), t("Item"), t("Order_Type"), t("Settlement"), price, qty, price * qty)


def main() -> None:
    print(f"Reading {SRC} ...")
    wb = load_workbook(SRC, read_only=True, data_only=True)
    ws = wb.active
    rows = ws.iter_rows(values_only=True)
    header = [str(h).strip() for h in next(rows)]
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        sys.exit(f"Missing columns: {missing}")
    idx = {c: header.index(c) for c in REQUIRED}

    if DB.exists():
        DB.unlink()
    con = sqlite3.connect(DB)
    con.execute("PRAGMA journal_mode=OFF")
    con.execute("PRAGMA synchronous=OFF")
    con.execute(SCHEMA)

    kept = skipped = 0
    batch = []
    insert = "INSERT INTO sales VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
    for r in rows:
        rec = clean(r, idx)
        if rec is None:
            skipped += 1
            continue
        batch.append(rec)
        if len(batch) >= 20_000:
            con.executemany(insert, batch)
            kept += len(batch)
            batch.clear()
    if batch:
        con.executemany(insert, batch)
        kept += len(batch)
    con.commit()
    print(f"Rows kept: {kept:,}  skipped: {skipped:,}")

    # Indexes on the columns we filter by. Built AFTER loading (much faster than inserting into indexed tables).
    for col in ["order_date", "outlet", "grp", "order_type", "settlement"]:
        con.execute(f"CREATE INDEX idx_sales_{col} ON sales({col})")
    con.execute("ANALYZE")
    con.commit()
    con.close()
    print(f"Wrote {DB} ({DB.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
