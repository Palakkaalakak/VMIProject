"""One-off, read-only: write az6 with every portfolio's support/buy levels and any watchlist tables (base64 text).
Skips Balanced and Mimmi. Never prints or stores the key."""
import base64, json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from phone_update import load

SKIP = {"Balanced", "Mimmi"}
db = load("admin", os.environ["VMI_KEY"])
tables = sorted(r[0] for r in db.execute("select name from sqlite_master where type='table'"))
out = ["# VMI supports and watchlists (from the latest admin backup)", "", "Tables: " + ", ".join(tables), ""]
cols = lambda t: [r[1] for r in db.execute(f"pragma table_info('{t}')")]
for p in db.execute("select * from portfolios order by id"):
    if p["name"] in SKIP:
        continue
    out.append(f"## {p['name']}")
    if "tranche_plans" in tables:
        tc = cols("tranche_plans")
        for r in db.execute("select * from tranche_plans where portfolio_id=? order by symbol", (p["id"],)):
            d = {k: r[k] for k in tc if k not in ("portfolio_id",)}
            try:
                lv = json.loads(d.pop("buy_levels") or "[]")
            except ValueError:
                lv = []
            levels = ", ".join(f"{x.get('price')} ({x.get('status','pending')}{', ' + str(x.get('pct') or x.get('weight') or '') if (x.get('pct') or x.get('weight')) else ''})" if isinstance(x, dict) else str(x) for x in lv)
            extra = "; ".join(f"{k}={v}" for k, v in d.items() if k not in ("id", "symbol") and v not in (None, ""))
            out.append(f"- {r['symbol']}: {levels}  [{extra}]")
    out.append("")
for t in tables:
    if "watch" in t.lower():
        tc = cols(t)
        out.append(f"## Table {t} ({', '.join(tc)})")
        for r in db.execute(f"select * from '{t}'"):
            out.append("- " + " | ".join(f"{k}={r[k]}" for k in tc))
        out.append("")
Path("az6").write_text(base64.b64encode("\n".join(out).encode()).decode())
print("az6 lines:", len(out))
