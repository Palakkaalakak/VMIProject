"""Read snapshots from the checkout without starting the VMI desktop backend."""
from __future__ import annotations

import base64
import gzip
import io
import json
import sqlite3
import threading
import time
from collections import deque
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from vmi.account_setup import ADMIN_ENTRY, cipher_for, unprotect
from vmi.accounts import ADMIN, password_hash, username, verify_password
from vmi.github_sync import MAX_BYTES, PREFIX

ROOT = Path(__file__).resolve().parents[1] / PREFIX
MAX_UNPACKED = 128 * 1024 * 1024
_DUMMY = password_hash("not-a-real-account")


class Attempts:
    def __init__(self):
        self.lock = threading.Lock()
        self.attempts = deque()

    def allow(self, name):
        with self.lock:
            now = time.monotonic()
            while self.attempts and self.attempts[0][0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 30 or sum(user == name for _, user in self.attempts) >= 6:
                return False
            self.attempts.append((now, name))
            return True


@dataclass(frozen=True)
class Session:
    username: str
    identity: bytes
    expires: float


class Viewer:
    def __init__(self, key: str, root: Path = ROOT):
        self.cipher = cipher_for(key)
        self.root = root

    def _identity(self, name):
        name = username(name)
        path = ADMIN_ENTRY if name == ADMIN else f"identities/{name}.fernet"
        try:
            return (self.root / path).read_bytes()
        except FileNotFoundError:
            return None

    def sign_in(self, name, password, second=""):
        name = username(name)
        if not password or max(len(password), len(second)) > 4096:
            return None
        identity = self._identity(name)
        record = unprotect(self.cipher, identity) if identity else {}
        if name == ADMIN:
            first_ok = verify_password(record.get("first", _DUMMY), password)
            second_ok = verify_password(record.get("second", _DUMMY), second)
            allowed = record.get("version") == 1 and first_ok and second_ok
        else:
            allowed = verify_password(record.get("hash", _DUMMY), password) and record.get("enabled") is True
        if allowed and identity:
            return Session(name, identity, time.monotonic() + 30 * 60)
        return None

    def active(self, session):
        current = self._identity(session.username)
        return (session.expires > time.monotonic() and current is not None
                and current == session.identity)

    def load(self, session):
        if not self.active(session):
            raise PermissionError("Sign in again")
        name = username(session.username)
        try:
            with (self.root / "accounts" / f"{name}.fernet").open("rb") as file:
                encrypted = file.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return None
        if len(encrypted) > MAX_BYTES:
            raise ValueError("Backup exceeds size limit")
        with gzip.GzipFile(fileobj=io.BytesIO(self.cipher.decrypt(encrypted))) as file:
            unpacked = file.read(MAX_UNPACKED + 1)
        if len(unpacked) > MAX_UNPACKED:
            raise ValueError("Workspace exceeds size limit")
        snapshot = json.loads(unpacked)
        if snapshot["name"] != name:
            raise ValueError("Backup belongs to a different account")
        if snapshot["db"] is None:
            return None
        return read_snapshot(base64.b64decode(snapshot["db"], validate=True))


def read_snapshot(data):
    if len(data) < 100 or not data.startswith(b"SQLite format 3\x00"):
        raise ValueError("Not a SQLite snapshot")
    with closing(sqlite3.connect(":memory:")) as db:
        # VMI's serialized snapshot contains all WAL pages; disable sidecar access.
        db.deserialize(data[:18] + b"\x01\x01" + data[20:])
        db.execute("PRAGMA query_only = ON")
        db.execute("PRAGMA trusted_schema = OFF")
        db.row_factory = sqlite3.Row
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}

        def rows(table, query, *params):
            return [dict(row) for row in db.execute(query, params)] if table in tables else []

        portfolios = rows("portfolios", "SELECT id, name, cash FROM portfolios ORDER BY name")
        for p in portfolios:
            p["positions"] = rows("positions", '''
                SELECT key AS Instrument, sec_type AS Type, qty AS Quantity, avg_cost AS "Average cost"
                FROM positions WHERE portfolio_id = ? AND qty != 0 ORDER BY key
            ''', p["id"])
            p["history"] = rows("daily_marks", '''
                SELECT day AS Date, value AS Equity, json_extract(data, '$.free_cash') AS "Free cash"
                FROM daily_marks WHERE portfolio_id = ? AND key = '__portfolio__' ORDER BY day
            ''', p["id"])
            p["trades"] = rows("trades", '''
                SELECT ts AS "Date / time", key AS Instrument, side AS Side, qty AS Quantity, price AS Price
                FROM trades WHERE portfolio_id = ? ORDER BY ts DESC, id DESC LIMIT 100
            ''', p["id"])
        watchlists = rows("watchlists", "SELECT id, name FROM watchlists ORDER BY name")
        for w in watchlists:
            w["items"] = rows("watch_items", '''
                SELECT symbol AS Symbol, intrinsic_value AS "Intrinsic value", last_price AS "Last saved price"
                FROM watch_items WHERE watchlist_id = ? ORDER BY symbol
            ''', w["id"])
        return portfolios, watchlists
