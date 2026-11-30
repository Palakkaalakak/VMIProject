"""One-time connection and administrator enrollment for all installations."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from vmi.github_sync import GitHub

REPOSITORY = "Palakkaalakak/VMIProject"
ADMIN_ENTRY = "setup/admin.fernet"


def cipher_for(key: str) -> Fernet:
    try:
        return Fernet(key.strip().encode("ascii"))
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Enter the VMI recovery key from the original setup.") from exc


def protect(cipher: Fernet, value: dict) -> bytes:
    return cipher.encrypt(json.dumps(value, separators=(",", ":")).encode())


def unprotect(cipher: Fernet, payload: bytes) -> dict:
    try:
        return json.loads(cipher.decrypt(payload))
    except InvalidToken as exc:
        raise ValueError("The recovery key does not match this VMI installation group.") from exc


def write_atomic(path: Path, data: bytes):
    """Keep secrets in the runtime data directory, owner-only where supported."""
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


class Connection:
    def __init__(self, token: str, key: str):
        self.github = GitHub(token.strip(), REPOSITORY)
        self.cipher = cipher_for(key)

    def admin(self) -> dict | None:
        found = self.github.entry(ADMIN_ENTRY)
        if not found:
            return None
        record = unprotect(self.cipher, found[0])
        if record.get("version") != 1 or not all(isinstance(record.get(k), str) for k in ("first", "second")):
            raise RuntimeError("The shared administrator record is invalid.")
        return record
