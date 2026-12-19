"""Business Analytics Dashboard - FastAPI backend.

All numbers come from SQL aggregates on a read-only SQLite file, so the browser
never receives raw rows (except for the CSV export). Results are cached in memory
per filter combination.
"""
import csv
import io
import sqlite3
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "sales.db"
STATIC = ROOT / "static"

app = FastAPI(title="Business Analytics Dashboard")
app.add_middleware(GZipMiddleware, minimum_size=500)


def connect() -> sqlite3.Connection:
    if not DB_PATH.exists():
        raise HTTPException(500, "Database missing. Run: python etl.py")
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def rows(con, sql, params=()):
    return [dict(r) for r in con.execute(sql, params).fetchall()]


# ---------- filters ----------
# Filters arrive as a hashable tuple so they can be used as an lru_cache key.
Filters = tuple  # (start, end, outlets, groups, order_types, settlements)


def make_filters(start, end, outlet, group, order_type, settlement) -> Filters:
    return (start or "", end or "", tuple(sorted(outlet or [])), tuple(sorted(group or [])),
            tuple(sorted(order_type or [])), tuple(sorted(settlement or [])))


def where(f: Filters, skip_dates: bool = False):
    start, end, outlets, groups, types, settles = f
    clauses, params = [], []
    if start and not skip_dates:
        clauses.append("order_date >= ?"); params.append(start)
    if end and not skip_dates:
        clauses.append("order_date <= ?"); params.append(end)
    for col, vals in (("outlet", outlets), ("grp", groups), ("order_type", types), ("settlement", settles)):
        if vals:
            clauses.append(f"{col} IN ({','.join('?' * len(vals))})")
            params.extend(vals)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def valid_date(s: Optional[str]):
    if s:
        try:
            date.fromisoformat(s)
        except ValueError:
            raise HTTPException(400, f"Bad date '{s}', use YYYY-MM-DD")
    return s


def common_params(
    start: Optional[str] = None, end: Optional[str] = None,
    outlet: list[str] = Query(default=[]), group: list[str] = Query(default=[]),
    order_type: list[str] = Query(default=[]), settlement: list[str] = Query(default=[]),
) -> Filters:
    return make_filters(valid_date(start), valid_date(end), outlet, group, order_type, settlement)


# ---------- queries ----------
KPI_SQL = """SELECT COALESCE(SUM(revenue),0) AS revenue, COUNT(DISTINCT bill_no) AS orders,
             COUNT(*) AS line_items, COALESCE(SUM(quantity),0) AS units FROM sales"""

DIMENSIONS = {"outlet": "outlet", "group": "grp", "order_type": "order_type", "settlement": "settlement"}

GRAIN_EXPR = {
    "day": "order_date",
    "week": "date(order_date, 'weekday 0', '-6 days')",   # Monday of that week
    "month": "substr(order_date, 1, 7) || '-01'",
}


def kpis(con, f: Filters):
    w, p = where(f)
    k = rows(con, KPI_SQL + w, p)[0]
    k["aov"] = k["revenue"] / k["orders"] if k["orders"] else 0
    k["items_per_order"] = k["line_items"] / k["orders"] if k["orders"] else 0
    return k


@lru_cache(maxsize=256)
def meta_cached():
    con = connect()
    try:
        r = rows(con, "SELECT MIN(order_date) AS min_date, MAX(order_date) AS max_date, COUNT(*) AS total_records, "
                      "COUNT(DISTINCT bill_no) AS total_orders FROM sales")[0]
        for key, col in DIMENSIONS.items():
            r[key + "s"] = [x[col] for x in rows(con, f"SELECT DISTINCT {col} FROM sales ORDER BY {col}")]
        return r
    finally:
        con.close()


@lru_cache(maxsize=256)
def dashboard_cached(f: Filters, grain: str):
    con = connect()
    try:
        w, p = where(f)
        meta = meta_cached()
        out = {"kpis": kpis(con, f)}

        # Comparison with the previous period of the same length (only if the user picked a range).
        start, end = f[0] or meta["min_date"], f[1] or meta["max_date"]
        d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
        span = (d1 - d0).days + 1
        prev_f = (str(d0 - timedelta(days=span)), str(d0 - timedelta(days=1))) + f[2:]
        out["previous"] = None
        if prev_f[1] >= meta["min_date"]:
            prev = kpis(con, prev_f)
            out["previous"] = {"revenue": prev["revenue"], "orders": prev["orders"], "aov": prev["aov"],
                               "start": prev_f[0], "end": prev_f[1]}

        if grain == "auto":
            grain = "day" if span <= 120 else ("week" if span <= 400 else "month")
        out["grain"] = grain
        g = GRAIN_EXPR[grain]
        out["timeseries"] = rows(con, f"SELECT {g} AS period, SUM(revenue) AS revenue, COUNT(DISTINCT bill_no) AS orders "
                                      f"FROM sales{w} GROUP BY period ORDER BY period", p)
        # Flag first/last week or month that is cut off by the range, so the UI can leave them out of the line.
        for r in out["timeseries"]:
            ps = date.fromisoformat(r["period"])
            if grain == "week":
                pe = ps + timedelta(days=6)
            elif grain == "month":
                pe = (ps.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
            else:
                pe = ps
            r["partial"] = ps < d0 or pe > d1
        for key, col in DIMENSIONS.items():
            out["by_" + key] = rows(con, f"SELECT {col} AS name, SUM(revenue) AS revenue, COUNT(DISTINCT bill_no) AS orders, "
                                         f"SUM(quantity) AS units FROM sales{w} GROUP BY {col} ORDER BY revenue DESC", p)
        out["top_items"] = rows(con, f"SELECT item AS name, grp AS category, SUM(revenue) AS revenue, SUM(quantity) AS units "
                                     f"FROM sales{w} GROUP BY item ORDER BY revenue DESC LIMIT 10", p)
        out["by_hour"] = rows(con, f"SELECT order_hour AS hour, SUM(revenue) AS revenue, COUNT(DISTINCT bill_no) AS orders "
                                   f"FROM sales{w} GROUP BY order_hour ORDER BY order_hour", p)
        out["insights"] = make_insights(out)
        return out
    finally:
        con.close()


def inr(x):
    return f"₹{x:,.0f}"


def make_insights(d):
    """Rule-based insights computed from the aggregates (no external AI call, so it is fast and free)."""
    k, tips = d["kpis"], []
    if not k["orders"]:
        return ["No data for the selected filters."]
    if len(d["by_outlet"]) > 1:
        top, low = d["by_outlet"][0], d["by_outlet"][-1]
        tips.append(f"{top['name']} is the top outlet with {inr(top['revenue'])} "
                    f"({top['revenue'] / k['revenue']:.0%} of revenue).")
        tips.append(f"{low['name']} is the weakest outlet at {inr(low['revenue'])} "
                    f"({top['revenue'] / low['revenue']:.1f}× less than {top['name']}).")
    ch = {x["name"]: x for x in d["by_order_type"]}
    if "Delivery" in ch and len(ch) > 1:
        tips.append(f"Delivery drives {ch['Delivery']['revenue'] / k['revenue']:.0%} of revenue "
                    f"- check aggregator commissions (Zomato/Swiggy) when judging margin.")
    best = max(d["by_hour"], key=lambda x: x["revenue"])
    tips.append(f"Peak trading hour is {best['hour']:02d}:00-{best['hour'] + 1:02d}:00 "
                f"({best['revenue'] / k['revenue']:.0%} of revenue) - staff up around it.")
    it = d["top_items"][0]
    tips.append(f"Best-selling item by revenue: {it['name']} ({inr(it['revenue'])}, {it['units']:,} units).")
    grp = d["by_group"][0]
    tips.append(f"{grp['name']} is the biggest category at {grp['revenue'] / k['revenue']:.0%} of revenue.")
    prev = d.get("previous")
    if prev and prev["revenue"]:
        ch_pct = k["revenue"] / prev["revenue"] - 1
        tips.append(f"Revenue is {'up' if ch_pct >= 0 else 'down'} {abs(ch_pct):.1%} vs the previous "
                    f"period ({prev['start']} to {prev['end']}).")
    return tips


@app.on_event("startup")
def warm_cache():
    """Pre-compute the default (unfiltered) view so the very first visitor gets an instant page."""
    if DB_PATH.exists():
        meta_cached()
        dashboard_cached(make_filters("", "", [], [], [], []), "auto")


# ---------- routes ----------
@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/meta")
def meta():
    return meta_cached()


@app.get("/api/dashboard")
def dashboard(f: Filters = Depends(common_params),
              grain: str = Query("auto", pattern="^(auto|day|week|month)$")):
    return dashboard_cached(f, grain)


@app.get("/api/export.csv")
def export_csv(f: Filters = Depends(common_params)):
    """Stream the filtered raw line items as CSV."""
    w, p = where(f)
    cols = ["bill_no", "outlet", "brand", "order_dt", "grp", "item", "order_type", "settlement", "price", "quantity", "revenue"]

    def gen():
        con = connect()
        try:
            buf = io.StringIO(); wr = csv.writer(buf)
            wr.writerow(["BillNo", "Outlet", "Brand", "Order_Datetime", "Group", "Item", "Order_Type", "Settlement",
                         "Price", "Quantity", "Line_Revenue"])
            yield buf.getvalue()
            cur = con.execute(f"SELECT {','.join(cols)} FROM sales{w} ORDER BY order_dt", p)
            while True:
                batch = cur.fetchmany(5000)
                if not batch:
                    break
                buf = io.StringIO(); wr = csv.writer(buf)
                wr.writerows(tuple(r) for r in batch)
                yield buf.getvalue()
        finally:
            con.close()

    return StreamingResponse(gen(), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=sales_export.csv"})


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
