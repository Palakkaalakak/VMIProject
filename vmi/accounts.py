"""Local identities, isolated SQLite workspaces and optional encrypted GitHub backup."""
from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet

from vmi.config import Settings
from vmi.github_sync import FundamentalSync, GitHub, pack

log = logging.getLogger(__name__)
ADMIN = "admin"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{2,31}")
SESSION_SECONDS = 12 * 3600


def username(value: str) -> str:
    name = value.strip().lower()
    if not NAME.fullmatch(name):
        raise ValueError("Use 3–32 letters, numbers, dashes or underscores for the username")
    return name


def password_hash(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    return f"{salt}:{digest}"


def secret_equal(first: str, second: str) -> bool:
    return hmac.compare_digest(first.encode(), second.encode())


def write_atomic(path: Path, data: bytes):
    temp = path.with_suffix(path.suffix + ".new")
    with temp.open("wb") as file:
        file.write(data)
    temp.replace(path)


@dataclass(frozen=True)
class Session:
    name: str
    workspace: str
    expires: float


class Accounts:
    def __init__(self, config: Settings):
        self.config = config
        self.root = config.data_dir / "accounts"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.sync_lock = threading.Lock()
        self.sessions: dict[str, Session] = {}
        self.challenges: dict[str, float] = {}
        self.attempts: dict[str, list[float]] = {}
        if bool(config.github_token) != bool(config.backup_key):
            raise RuntimeError("Configure both VMI_GITHUB_TOKEN and VMI_BACKUP_KEY, or neither")
        self.github = GitHub(config.github_token, config.github_backup_repo) if config.github_token else None
        self.cipher = Fernet(config.backup_key.encode()) if self.github else None
        self.fundamentals = FundamentalSync(self.github) if self.github else None
        self.sync_error: str | None = None
        self.last_sync: float | None = None
        self._dummy = password_hash(secrets.token_hex())

    def db(self, name: str) -> Path:
        return self.root / f"{username(name)}.db"

    def record(self, name: str) -> dict | None:
        path = self.root / f"{username(name)}.json"
        return json.loads(path.read_bytes()) if path.exists() else None

    def _save(self, name: str, record: dict):
        write_atomic(self.root / f"{username(name)}.json", json.dumps(record).encode())

    def _restore_missing(self, name: str) -> dict | None:
        record = self.record(name)
        if record or not self.github:
            return record
        file = f"{name}.fernet"
        sha = self.github.files("accounts").get(file)
        if not sha:
            return None
        payload = self.cipher.decrypt(self.github.read(f"accounts/{file}"))
        data = json.loads(gzip.decompress(payload))
        if data["name"] != name:
            raise RuntimeError("GitHub backup does not match the requested account")
        if data["db"] and not self.db(name).exists():
            write_atomic(self.db(name), base64.b64decode(data["db"]))
        record = {**data["account"], "sha": sha, "digest": hashlib.sha256(payload).hexdigest()}
        self._save(name, record)
        return record

    def register(self, name: str, password: str):
        if name == ADMIN:
            raise ValueError("That username is reserved")
        self.validate_password(password)
        with self.lock:
            if self._restore_missing(name):
                raise ValueError("That username already exists")
            self._save(name, {"hash": password_hash(password), "enabled": True})

    def login(self, name: str, password: str) -> bool:
        if name == ADMIN:
            return False
        with self.lock:
            record = self._restore_missing(name)
            encoded = record["hash"] if record else self._dummy
            valid = secret_equal(encoded, password_hash(password, encoded.split(":", 1)[0]))
            return bool(record and record["enabled"] and valid)

    @staticmethod
    def validate_password(password: str):
        if len(password) < 8:
            raise ValueError("Use at least 8 characters for the password")

    def attempt(self, source: str) -> bool:
        with self.lock:
            now = time.monotonic()
            self.attempts = {k: a for k, v in self.attempts.items() if (a := [t for t in v if now - t < 60])}
            bucket = self.attempts.setdefault(source, [])
            if len(bucket) >= 12:
                return False
            bucket.append(now)
            return True

    def challenge(self, password: str) -> str | None:
        with self.lock:
            first, second = self.config.admin_password, self.config.admin_second_password
            if not first or not second or not secret_equal(first, password):
                return None
            now = time.monotonic()
            self.challenges = {k: v for k, v in self.challenges.items() if v > now}
            token = secrets.token_urlsafe(32)
            self.challenges[token] = now + 120
            return token

    def admin_login(self, token: str, password: str) -> bool:
        with self.lock:
            expires = self.challenges.pop(token, 0)
            if expires <= time.monotonic() or not secret_equal(self.config.admin_second_password, password):
                return False
            if not self._restore_missing(ADMIN):
                if self.config.import_legacy_to_admin:
                    from contextlib import closing
                    legacy = self.config.data_dir / "vmi.db"
                    if not self.config.db_url and legacy.is_file() and not self.db(ADMIN).exists():
                        with closing(sqlite3.connect(legacy)) as source, closing(sqlite3.connect(self.db(ADMIN))) as target:
                            source.backup(target)
                self._save(ADMIN, {"enabled": True})
            return True

    def issue(self, name: str) -> str:
        with self.lock:
            now = time.monotonic()
            self.sessions = {k: v for k, v in self.sessions.items() if v.expires > now}
            token = secrets.token_urlsafe(32)
            self.sessions[token] = Session(name, name, now + SESSION_SECONDS)
            return token

    def session(self, token: str) -> Session | None:
        with self.lock:
            value = self.sessions.get(token)
            return value if value and value.expires > time.monotonic() else None

    def logout(self, token: str):
        with self.lock:
            self.sessions.pop(token, None)

    def names(self) -> list[str]:
        return sorted(p.stem for p in self.root.glob("*.json") if NAME.fullmatch(p.stem))

    def directory(self) -> list[dict]:
        with self.lock:
            names = set(self.names())
            if self.github:
                try:
                    names.update(f.removesuffix(".fernet") for f in self.github.files("accounts") if f.endswith(".fernet"))
                except RuntimeError:
                    pass
            return [{"username": name, "enabled": (self.record(name) or {}).get("enabled")}
                    for name in sorted(names - {ADMIN}) if NAME.fullmatch(name)]

    def manage(self, name: str, *, enabled: bool | None = None, password: str | None = None):
        if name == ADMIN:
            raise ValueError("Set administrator credentials in local configuration")
        with self.lock:
            record = self._restore_missing(name)
            if not record:
                raise ValueError("Account not found")
            if password is not None:
                self.validate_password(password)
                record["hash"] = password_hash(password)
            if enabled is not None:
                record["enabled"] = enabled
            self._save(name, record)
            self.sessions = {token: s for token, s in self.sessions.items() if s.name != name}

    def select(self, token: str, target: str):
        with self.lock:
            session = self.session(token)
            if not session or session.name != ADMIN or not self._restore_missing(target):
                raise ValueError("Workspace not found")
            self.sessions[token] = Session(ADMIN, target, session.expires)

    def _snapshot(self, name: str) -> str | None:
        path = self.db(name)
        if not path.exists():
            return None
        from contextlib import closing

        with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(":memory:")) as copy:
            source.backup(copy)
            return base64.b64encode(copy.serialize()).decode()

    def sync(self):
        if not self.github or not self.sync_lock.acquire(blocking=False):
            return
        errors = []
        try:
            # Pull the shared market cache even if an account has a backup conflict.
            try:
                self.fundamentals.sync()
            except Exception as exc:
                log.warning("Fundamentals sync failed: %s", type(exc).__name__)
                errors.append("Fundamentals sync failed")
            remote = self.github.files("accounts")
            for name in self.names():
                try:
                    self._sync_account(name, remote)
                except Exception as exc:
                    log.warning("Account backup failed for %s: %s", name, type(exc).__name__)
                    errors.append(f"Backup failed for {name}")
        except Exception as exc:
            log.warning("GitHub sync failed: %s", type(exc).__name__)
            errors.append("GitHub sync unavailable")
        finally:
            self.sync_error = "; ".join(errors) or None
            if not errors:
                self.last_sync = time.time()
            self.sync_lock.release()

    def _sync_account(self, name: str, remote: dict):
        with self.lock:
            record = self.record(name)
            account = {k: v for k, v in record.items() if k in {"hash", "enabled"}}
            payload = pack({"name": name, "account": account, "db": self._snapshot(name)})
            digest = hashlib.sha256(payload).hexdigest()
            file = f"{name}.fernet"
            if remote.get(file) != record.get("sha"):
                raise RuntimeError("Backup changed on another server; local data retained")
            if digest != record.get("digest"):
                sha = self.github.write(f"accounts/{file}", self.cipher.encrypt(payload), record.get("sha"))
                self._save(name, {**record, "sha": sha, "digest": digest})
