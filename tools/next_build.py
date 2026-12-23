"""When should the phone-update build run next? Prints wait=<seconds>, build=<true|false>, target=<epoch> for $GITHUB_OUTPUT.

GitHub starts scheduled workflows hours late or drops them, so phone-scheduler.yml keeps one run waiting until each build
time below (20 minutes before each delivery fetch), starts phone-update.yml, then starts itself again."""
import sys
from datetime import datetime, timedelta, timezone

# (weekday Mon=0, hour, minute) in UTC
TARGETS = [(d, h, m) for d in (1, 2, 3, 4) for h, m in ((0, 50), (8, 50), (14, 50))] + [(5, 0, 50), (0, 21, 5)]
MAX_WAIT = 5 * 3600 + 20 * 60  # a job may run 6 hours


def plan(now: datetime, after: float | None) -> tuple[int, bool, int]:
    floor = after + 60 if after else (now - timedelta(minutes=10)).timestamp()
    best = None
    for day in range(8):
        base = (now + timedelta(days=day)).replace(hour=0, minute=0, second=0, microsecond=0)
        for d, h, m in TARGETS:
            if base.weekday() == d:
                t = base.replace(hour=h, minute=m).timestamp()
                if t >= floor and (best is None or t < best):
                    best = t
    wait = max(0, int(best - now.timestamp()))
    if wait > MAX_WAIT:
        return MAX_WAIT, False, int(after or 0)
    return wait, True, int(best)


if __name__ == "__main__":
    after = float(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1] not in ("", "0") else None
    w, b, t = plan(datetime.now(timezone.utc), after)
    print(f"wait={w}\nbuild={'true' if b else 'false'}\ntarget={t}")
