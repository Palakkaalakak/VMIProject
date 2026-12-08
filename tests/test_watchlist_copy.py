"""Watchlist CSV import (update / skip) and copy / duplicate between lists."""
from vmi.watchlist import service as wl


def items(wid):
    return {i["symbol"]: i for i in wl.get(wid)["items"]}


def test_import_round_trips_export_and_never_erases(temp_db, monkeypatch):
    monkeypatch.setattr(wl, "enrich", lambda i, price=None: i)
    w = wl.create("a")["id"]
    wl.upsert_item(w, "AAPL", 200, [180, 160], iv_source="auto")
    same = wl.import_text(w, "symbol,iv,supports\nAAPL,200.0,180.0;160.0\n")
    assert same["skipped"] == ["AAPL"] and items(w)["AAPL"]["iv_source"] == "auto"
    skip = wl.import_text(w, "Symbol,IV\nAAPL,250\nMSFT,\n", update=False)
    assert skip["added"] == ["MSFT"] and skip["skipped"] == ["AAPL"]
    up = wl.import_text(w, "\ufeffTICKER,Supports\nAAPL,\nMSFT,400;380\n123,1\nV,abc\n")
    assert up["updated"] == ["MSFT"] and up["skipped"] == ["AAPL"] and len(up["bad"]) == 2
    assert items(w)["AAPL"]["supports"] == [180, 160] and "V" not in items(w)
    assert wl.import_text(w, "symbol\nNKE\n")["added"] == ["NKE"]


def test_copy_and_duplicate(temp_db, monkeypatch):
    monkeypatch.setattr(wl, "enrich", lambda i, price=None: i)
    a, b = wl.create("a")["id"], wl.create("b")["id"]
    wl.upsert_item(a, "AAPL", 200, [180], notes="n")
    wl.upsert_item(a, "MSFT", 500, [400], iv_source="auto")
    wl.upsert_item(a, "V", stage="review")
    wl.upsert_item(b, "AAPL", 150, [100])
    assert wl.copy_from(b, a, fields=["supports"], add_missing=False)["updated"] == []
    wl.copy_from(b, a, fields=["supports"], update=True, add_missing=False)
    assert set(items(b)) == {"AAPL"} and items(b)["AAPL"]["supports"] == [180] and items(b)["AAPL"]["intrinsic_value"] == 150
    assert wl.copy_from(b, a, symbols=["MSFT"])["added"] == ["MSFT"]
    assert items(b)["MSFT"]["iv_source"] == "auto"
    d = items(wl.duplicate(a, "c")["id"])
    assert d["AAPL"]["iv_source"] == "manual" and d["AAPL"]["notes"] == "n" and d["V"]["stage"] == "review"
