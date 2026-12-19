# Burger Town – Sales Analytics Dashboard

Web dashboard over ~300K restaurant line items (110K orders, 6 outlets, Jun 2025 – Jun 2026).

**Live URL:** `<paste your Render URL here>`  
**Repo:** `<paste your GitHub URL here>`

## Features
- KPIs: revenue, orders, average order value, items per order, record count – with change vs the previous period of equal length
- Charts: revenue trend (day/week/month), revenue by outlet, top 10 items, order type (doughnut), category, payment channel, hour of day
- Filters: date range + quick ranges, outlet, category, order type, payment channel (multi-select)
- Extras: CSV export of the filtered rows, rule-based insights, "Table" view on every chart, dark mode, responsive layout

## Run locally
```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python etl.py                                          # builds data/sales.db (~20 s, one time)
uvicorn app.main:app --reload                          # open http://localhost:8000
```
Tests: `pip install pytest httpx && pytest`

## Architecture
```
sales.xlsx --(etl.py, once)--> sales.db (SQLite) --(FastAPI: SQL GROUP BY + in-memory cache)--> JSON --> Chart.js page
```
- **Backend:** FastAPI. One `/api/dashboard` endpoint returns every number the page needs for the current filters, so the page makes one request per filter change.
- **Frontend:** a single static HTML page + Chart.js (vendored in `static/vendor`, no CDN, no build step).
- **Deploy:** Render. The build step runs `pip install` and `python etl.py`, so the database is created on the server from the Excel file in `data/`.

## Key decisions and why
1. **Database vs reading the file.** Parsing the .xlsx takes ~20 s, so it cannot happen per request. I convert it once (ETL) into SQLite. A 300K-row table is small, SQLite needs no separate server, and indexed `GROUP BY` queries return in tens of milliseconds. Postgres would add cost and setup with no benefit at this size; I would move to it for multi-user writes or tens of millions of rows.
2. **Aggregate in SQL, never send raw rows to the browser.** The page receives a few KB of JSON instead of 300K rows (the CSV export is the only place raw rows leave, and it is streamed).
3. **Derived columns at load time.** `order_date`, `order_hour` and `revenue = price × quantity` are stored, so queries need no date parsing or arithmetic.
4. **Indexes** on date, outlet, category, order type and payment channel – the columns users filter by.
5. **Caching.** `lru_cache` keyed by the filter combination; the default view is pre-computed at startup. Cached responses take ~3 ms; uncached ones ~80–450 ms. The database is read-only, so the cache never goes stale. Responses are gzip-compressed.
6. **Streaming ETL.** `openpyxl` read-only mode inserts rows in batches (low memory), so the build fits a 512 MB free instance.
7. **Frontend responsiveness.** Filter changes are debounced (150 ms) and an in-flight request is cancelled when a newer one starts.

## Assumptions and trade-offs
- **Order count** = distinct `BillNo`. A bill's date, outlet, order type and settlement are the same on every line (verified), so grouping by them is safe.
- **Revenue** = `Price × Quantity` per line. Prices are treated as the final amount (no tax/discount columns exist). 8,611 rows have price 0 (free BBQ/Mayo dips); they are kept – they count as records and units but add no revenue.
- **Currency** is assumed to be INR (Bengaluru outlets).
- **Partial periods:** the data starts mid-day on 17 Jun 2025 and ends 16 Jun 2026, so the first/last week or month is incomplete; these are left out of the trend line (but shown in the table) to avoid a misleading drop.
- "Last N days" presets count back from the last date in the data, not today.
- **Cold starts:** Render's free plan sleeps after inactivity; the first visit after a sleep takes ~30–60 s.
- **Insights** are rule-based calculations on the filtered data (no LLM call), so they are instant and free, but not open-ended.
- The cache lives in process memory: it is per-instance and cleared on restart (fine for one instance).

## Data profile (from analysis)
300,000 rows · 110,478 orders · 6 outlets · 7 categories · 45 items · no missing values · no duplicates · one brand.
Delivery is fully via ZomatoPay/SwiggyPay; Dineout appears only for Dine-In/Takeaway.

## Project structure
```
app/main.py        API + caching
etl.py             Excel -> SQLite
static/index.html  dashboard UI
tests/             API tests
render.yaml        deployment config
data/sales.xlsx    source data
```

## What I would do next
Postgres + materialised daily aggregates for much larger data, authentication, saved filter views, and an LLM-written summary on top of the aggregates.
