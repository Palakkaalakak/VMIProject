"""Explicitly saved transcripts in a separate encrypted GitHub record per login/workspace."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import BaseModel, Field

from vmi.account_setup import protect, unprotect
from vmi.github_sync import WriteConflict


class Turn(BaseModel):
    question: str = Field(min_length=1, max_length=120000)
    answer: str = Field(min_length=1, max_length=120000)
    model: str = Field(default="", max_length=200)
    research: list[dict] | None = Field(default=None, max_length=16)
    lookups: list[dict] | None = Field(default=None, max_length=32)


class SaveChat(BaseModel):
    revision: str | None = Field(default=None, max_length=32)
    turns: list[Turn] = Field(min_length=1, max_length=100)


class Library:
    def __init__(self, connection, login):
        self.connection = connection
        identity = f"{login.name}:{login.workspace}"
        self.path = f"chats/{hashlib.sha256(identity.encode()).hexdigest()}.fernet"
        self.identity = identity

    def _load(self):
        found = self.connection.github.entry(self.path)
        if found is None:
            return {}, None
        payload, sha = found
        record = unprotect(self.connection.cipher, payload)
        if record.get("version") != 1 or record.get("owner") != self.identity or not isinstance(record.get("chats"), dict):
            raise RuntimeError("Saved chat library could not be verified.")
        return record["chats"], sha

    def _write(self, chats, sha):
        record = {"version": 1, "owner": self.identity, "chats": chats}
        payload = protect(self.connection.cipher, record)
        # Keep under the 1 MB GitHub Contents API limit for JSON/base64 reads.
        if len(payload) > 900_000:
            raise ValueError("Saved chat storage is full. Remove an older chat or shorten this transcript.")
        self.connection.github.write(self.path, payload, sha)

    def list(self):
        chats, _ = self._load()
        return sorted(({k: v for k, v in chat.items() if k != "turns"} for chat in chats.values()),
                      key=lambda chat: chat["updated_at"], reverse=True)

    @staticmethod
    def _get(chats, chat_id):
        if chat_id not in chats:
            raise KeyError(chat_id)
        return chats[chat_id]

    def get(self, chat_id):
        return self._get(self._load()[0], chat_id)

    def save(self, body: SaveChat, chat_id=None, portfolio_id=None):
        chats, sha = self._load()
        if chat_id is None:
            if len(chats) >= 40:
                raise ValueError("You can save up to 40 chats. Remove an older chat first.")
            chat_id = uuid4().hex
        else:
            previous = self._get(chats, chat_id)
            self._check_revision(previous, body.revision)
            portfolio_id = previous["portfolio_id"]
        turns = [turn.model_dump(exclude_none=True) for turn in body.turns]
        # Reject non-JSON or excessive transcript data instead of saving a partial chat.
        if len(json.dumps(turns, allow_nan=False)) > 400_000:
            raise ValueError("This transcript is too large to save. Start a new conversation to continue.")
        chat = {"id": chat_id, "revision": uuid4().hex, "portfolio_id": portfolio_id,
                "title": " ".join(turns[0]["question"].split())[:100] or "Untitled chat",
                "updated_at": datetime.now(timezone.utc).isoformat(), "turns": turns}
        chats[chat_id] = chat
        self._write(chats, sha)
        return chat

    @staticmethod
    def _check_revision(chat, revision):
        if chat["revision"] != revision:
            raise WriteConflict("This chat changed on another device. Reopen it, or save your draft as a copy.")

    def delete(self, chat_id, revision):
        chats, sha = self._load()
        self._check_revision(self._get(chats, chat_id), revision)
        del chats[chat_id]
        self._write(chats, sha)
