from vmi import store
from vmi.watchlist import service


def test_cleared_alerts_stay_cleared_but_rows_remain_for_dedup(temp_db):
    for sym in ("AAA", "BBB", "CCC"):
        store.add_alert(sym, "buy_level", "hit")
    first = service.alerts()[-1]["id"]

    service.clear([first])
    assert [a["symbol"] for a in service.alerts()] == ["CCC", "BBB"]
    assert [a["symbol"] for a in service.alerts(True)] == ["CCC", "BBB"]

    service.clear()
    assert service.alerts() == []
    with store.session() as s:
        assert s.query(store.Alert).count() == 3
