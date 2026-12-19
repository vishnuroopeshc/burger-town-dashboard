"""Run with:  pip install pytest httpx && pytest   (needs data/sales.db -> run `python etl.py` first)"""
from fastapi.testclient import TestClient
from app.main import app

c = TestClient(app)


def test_meta():
    m = c.get("/api/meta").json()
    assert m["total_records"] == 300_000 and "Koramangala" in m["outlets"]


def test_dashboard_totals():
    d = c.get("/api/dashboard").json()
    assert d["kpis"]["orders"] == 110_478 and d["kpis"]["revenue"] == 69_480_952


def test_filters_reduce_results():
    all_ = c.get("/api/dashboard").json()["kpis"]["revenue"]
    one = c.get("/api/dashboard?outlet=HSR%20Layout&start=2026-01-01&end=2026-03-31").json()["kpis"]["revenue"]
    assert 0 < one < all_


def test_bad_date_rejected():
    assert c.get("/api/dashboard?start=31-12-2025").status_code == 400


def test_empty_result_is_handled():
    d = c.get("/api/dashboard?start=2030-01-01&end=2030-01-02").json()
    assert d["kpis"]["orders"] == 0


def test_csv_export_header():
    r = c.get("/api/export.csv?start=2026-06-16&end=2026-06-16")
    assert r.text.splitlines()[0].startswith("BillNo,Outlet")
