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
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet

from vmi.account_setup import ADMIN_ENTRY, REPOSITORY, Connection, protect, unprotect, write_atomic
from vmi.config import Settings
from vmi.github_sync import FundamentalSync, GitHub, GitHubError, WriteConflict, pack

log = logging.getLogger(__name__)
ADMIN = "admin"
SIGNUP_ENTRY = "setup/signup.fernet"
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


def verify_password(encoded: str, password: str) -> bool:
    return secret_equal(encoded, password_hash(password, encoded.split(":", 1)[0]))


class RegistrationClosed(ValueError):
    pass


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
        self.challenges: dict[str, tuple[float, str]] = {}
        self.attempts: dict[str, list[float]] = {}
        self.connection: Connection | None = None
        self.github: GitHub | None = None
        self.cipher: Fernet | None = None
        self.fundamentals: FundamentalSync | None = None
        self.connection_file = self.root / "_connection.json"
        if self.connection_file.exists():
            local = json.loads(self.connection_file.read_bytes())
            self._activate(Connection(local["token"], local["key"]))
        self.sync_error: str | None = None
        self.last_sync: float | None = None
        self._dummy = password_hash(secrets.token_hex())

    def _activate(self, connection: Connection):
        if self.connection:
            self.connection.github.client.close()
        self.connection = connection
        self.github, self.cipher = connection.github, connection.cipher
        self.fundamentals = FundamentalSync(connection.github)

    def _connect(self, connection: Connection, token: str, key: str):
        write_atomic(self.connection_file, json.dumps({"token": token.strip(), "key": key.strip()}).encode())
        self._activate(connection)

    def check_setup(self, token: str):
        # Never assume a network or permissions failure means there is no administrator.
        github = GitHub(token.strip(), REPOSITORY)
        with github.client:
            return {"admin_exists": github.entry(ADMIN_ENTRY) is not None}

    def join(self, token: str, key: str):
        with self.sync_lock, self.lock:
            connection = Connection(token, key)
            try:
                if not connection.admin():
                    raise RuntimeError("No shared administrator yet. Complete the first setup instead.")
                self._connect(connection, token, key)
            except Exception:
                connection.github.client.close()
                raise

    def enroll_admin(self, token: str, key: str, first: str, second: str, import_legacy: bool = False):
        self.validate_password(first)
        self.validate_password(second)
        if secret_equal(first, second):
            raise ValueError("Choose two different passwords.")
        with self.sync_lock, self.lock:
            if self.connection:
                raise RuntimeError("This installation is already connected. Sign in as admin instead.")
            connection = Connection(token, key)
            try:
                if connection.github.entry(ADMIN_ENTRY):
                    raise RuntimeError("The shared administrator already exists. Connect to the existing setup instead.")
                record = {"version": 1, "first": password_hash(first), "second": password_hash(second)}
                connection.github.write(ADMIN_ENTRY, protect(connection.cipher, record), None)
            except WriteConflict as exc:
                raise RuntimeError("Could not claim the administrator. Check whether another installation finished setup first.") from exc
            finally:
                connection.github.client.close()
            self._connect(Connection(token, key), token, key)
            if import_legacy:
                self._import_legacy()
            self._ensure_admin_workspace()

    def _import_legacy(self):
        legacy = self.config.data_dir / "vmi.db"
        if not self.config.db_url and legacy.is_file() and not self.db(ADMIN).exists():
            with closing(sqlite3.connect(legacy)) as source, closing(sqlite3.connect(self.db(ADMIN))) as target:
                source.backup(target)

    def _ensure_admin_workspace(self):
        if not self._restore_missing(ADMIN):
            self._save(ADMIN, {"enabled": True})

    def _require_connection(self) -> Connection:
        if not self.connection:
            raise RuntimeError("Connect this installation to GitHub before signing in or creating an account.")
        return self.connection

    @staticmethod
    def _identity_path(name: str):
        return f"identities/{username(name)}.fernet"

    def _identity(self, name: str):
        connection = self._require_connection()
        saved = connection.github.entry(self._identity_path(name))
        return (unprotect(connection.cipher, saved[0]), saved[1]) if saved else (None, None)

    def _write_identity(self, name: str, identity: dict, sha: str | None):
        connection = self._require_connection()
        return connection.github.write(self._identity_path(name), protect(connection.cipher, identity), sha)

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

    def signup_enabled(self) -> bool:
        with self.lock:
            if not self.config.signup_enabled:
                return False
            if not self.connection:
                return True
            saved = self.connection.github.entry(SIGNUP_ENTRY)
            if not saved:
                return True
            value = unprotect(self.connection.cipher, saved[0]).get("enabled")
            if type(value) is not bool:
                raise RuntimeError("The shared registration setting is invalid.")
            return value

    def set_signup_enabled(self, enabled: bool) -> bool:
        with self.lock:
            connection = self._require_connection()
            saved = connection.github.entry(SIGNUP_ENTRY)
            connection.github.write(SIGNUP_ENTRY, protect(connection.cipher, {"enabled": enabled}),
                                    saved[1] if saved else None)
            return enabled and self.config.signup_enabled

    def register(self, name: str, password: str):
        if name == ADMIN:
            raise ValueError("That username is reserved")
        self.validate_password(password)
        with self.lock:
            if not self.signup_enabled():
                raise RegistrationClosed("New account registration is closed.")
            existing, _ = self._identity(name)
            if existing:
                raise ValueError("That username already exists")
            legacy = self.record(name)
            if legacy and legacy.get("hash") and not verify_password(legacy["hash"], password):
                raise ValueError("Use the existing local password to connect this account.")
            identity = {"hash": password_hash(password), "enabled": True}
            sha = self._write_identity(name, identity, None)
            self._save_member(name, legacy or {}, identity, sha)

    def _save_member(self, name: str, record: dict, identity: dict, sha: str):
        self._save(name, {**{k: v for k, v in record.items() if k != "hash"},
                          "enabled": identity["enabled"], "identity_sha": sha})

    def login(self, name: str, password: str) -> bool:
        if name == ADMIN:
            return False
        with self.lock:
            identity, sha = self._identity(name)
            if not verify_password(identity["hash"] if identity else self._dummy, password) or not identity or not identity["enabled"]:
                return False
            record = self._restore_missing(name) or {}
            if record.get("hash") and not verify_password(record["hash"], password):
                raise RuntimeError("A different local account already owns that username on this installation.")
            if record.get("identity_sha") != sha:
                self._save_member(name, record, identity, sha)
            return True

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

    def challenge(self, password: str, target: str = ADMIN) -> str | None:
        with self.lock:
            admin = self._require_connection().admin()
            if not admin or not verify_password(admin["first"], password):
                return None
            now = time.monotonic()
            self.challenges = {k: v for k, v in self.challenges.items() if v[0] > now}
            token = secrets.token_urlsafe(32)
            self.challenges[token] = (now + 120, username(target))
            return token

    def admin_login(self, token: str, password: str) -> str | None:
        with self.lock:
            expires, target = self.challenges.pop(token, (0, ADMIN))
            if expires <= time.monotonic():
                return None
            admin = self._require_connection().admin()
            if not admin or not verify_password(admin["second"], password):
                return None
            self._open_workspace(target)
            return target

    def issue(self, name: str, workspace: str | None = None) -> str:
        with self.lock:
            now = time.monotonic()
            self.sessions = {k: v for k, v in self.sessions.items() if v.expires > now}
            token = secrets.token_urlsafe(32)
            self.sessions[token] = Session(name, workspace or name, now + SESSION_SECONDS)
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
            connection = self._require_connection()
            return [{"username": name, "enabled": identity["enabled"]}
                    for file in sorted(connection.github.files("identities"))
                    if file.endswith(".fernet") and NAME.fullmatch(name := file.removesuffix(".fernet"))
                    if (identity := self._identity(name)[0])]

    def manage(self, name: str, *, enabled: bool | None = None, password: str | None = None):
        if name == ADMIN:
            raise ValueError("Administrator credentials are shared and cannot be changed here.")
        with self.lock:
            identity, sha = self._identity(name)
            if not identity:
                raise ValueError("Account not found")
            if password is not None:
                self.validate_password(password)
                identity["hash"] = password_hash(password)
            if enabled is not None:
                identity["enabled"] = enabled
            next_sha = self._write_identity(name, identity, sha)
            if (record := self.record(name)) and record.get("identity_sha"):
                self._save_member(name, record, identity, next_sha)
            self.sessions = {token: s for token, s in self.sessions.items() if s.name != name}

    def _open_workspace(self, target: str):
        if target == ADMIN:
            self._ensure_admin_workspace()
            return
        identity, sha = self._identity(target)
        if not identity:
            raise ValueError("Workspace not found")
        record = self._restore_missing(target) or {}
        if record.get("hash"):
            raise RuntimeError("This local account must be linked by its owner before opening it here.")
        self._save_member(target, record, identity, sha)

    def select(self, token: str, target: str):
        with self.lock:
            session = self.session(token)
            if not session or session.name != ADMIN:
                raise ValueError("Workspace not found")
            self._open_workspace(target)
            self.sessions[token] = Session(session.name, target, session.expires)

    def copy_workspace(self, source: str, destination: str, reason: str, token: str) -> str:
        """Replace workspace data, not identity. Preserve a private, encrypted pre-copy snapshot."""
        source, destination = username(source), username(destination)
        if source == destination or not reason.strip():
            raise ValueError("Choose two different workspaces and provide a reason.")
        with self.lock:
            login = self.session(token)
            if not login or login.name != ADMIN:
                raise ValueError("Administrator access required.")
            self._open_workspace(source)
            self._open_workspace(destination)
            if not self.db(source).is_file():
                raise ValueError("The source has no workspace data to copy.")
            from vmi import store
            from vmi.workspaces import workspace

            # Bring a downloaded older workspace up to the running schema before copying it.
            scope = workspace.set(self.db(source))
            try:
                store.engine()
            finally:
                workspace.reset(scope)
            operation = secrets.token_hex(12)
            history = self.root / "workspace-copies"
            history.mkdir(mode=0o700, exist_ok=True)
            checkpoint = {"source": source, "destination": destination, "reason": reason.strip(),
                          "actor": login.name, "ts": time.time(), "previous_db": self._snapshot(destination)}
            cipher = self._require_connection().cipher
            write_atomic(history / f"{operation}.fernet", cipher.encrypt(pack(checkpoint)))
            # Use SQLite's online backup API in both directions rather than replacing an open DB file.
            with closing(sqlite3.connect(self.db(source).resolve().as_uri() + "?mode=ro", uri=True)) as src, \
                 closing(sqlite3.connect(self.db(destination), timeout=30)) as dst:
                src.backup(dst)
            self.sessions = {key: s for key, s in self.sessions.items()
                             if key == token or s.workspace != destination}
            return operation

    def _snapshot(self, name: str) -> str | None:
        path = self.db(name)
        if not path.exists():
            return None
        with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(":memory:")) as copy:
            source.backup(copy)
            return base64.b64encode(copy.serialize()).decode()

    def sync(self):
        if not self.github or not self.sync_lock.acquire(blocking=False):
            return
        errors = []
        github_errors = []
        try:
            # Pull the shared market cache even if an account has a backup conflict.
            try:
                self.fundamentals.sync()
            except GitHubError as exc:
                if exc.status_code == 401:
                    raise  # Both syncs use the same rejected token.
                github_errors.append(str(exc))
            except Exception as exc:
                log.warning("Fundamentals sync failed: %s", type(exc).__name__)
                errors.append("Fundamentals sync failed")
            remote = self.github.files("accounts")
            identities = self.github.files("identities")
            for name in self.names():
                try:
                    with self.lock:
                        if name != ADMIN:
                            record = self.record(name)
                            if not record or not record.get("identity_sha"):
                                continue
                            if identities.get(f"{name}.fernet") != record["identity_sha"]:
                                identity, sha = self._identity(name)
                                self.sessions = {key: s for key, s in self.sessions.items() if s.name != name}
                                if not identity:
                                    self._save(name, {**record, "enabled": False})
                                    continue
                                self._save_member(name, record, identity, sha)
                        self._sync_account(name, remote)
                except GitHubError as exc:
                    if exc.status_code == 401:
                        raise
                    github_errors.append(str(exc))
                except Exception as exc:
                    log.warning("Account backup failed for %s: %s", name, type(exc).__name__)
                    errors.append(f"Backup failed for {name}")
        except GitHubError as exc:
            github_errors.append(str(exc))
        except Exception as exc:
            log.warning("GitHub sync failed: %s", type(exc).__name__)
            errors.append("GitHub sync unavailable")
        finally:
            github_errors = list(dict.fromkeys(github_errors))
            status = "; ".join(github_errors + errors) or None
            if github_errors and status != self.sync_error:
                log.warning("GitHub sync: %s", "; ".join(github_errors))
            self.sync_error = status
            if not status:
                self.last_sync = time.time()
            self.sync_lock.release()

    def _sync_account(self, name: str, remote: dict):
        with self.lock:
            record = self.record(name)
            account = {"enabled": record["enabled"]}
            payload = pack({"name": name, "account": account, "db": self._snapshot(name)})
            digest = hashlib.sha256(payload).hexdigest()
            file = f"{name}.fernet"
            if remote.get(file) != record.get("sha"):
                raise RuntimeError("Backup changed on another server; local data retained")
            if digest != record.get("digest"):
                sha = self.github.write(f"accounts/{file}", self.cipher.encrypt(payload), record.get("sha"))
                self._save(name, {**record, "sha": sha, "digest": digest})
