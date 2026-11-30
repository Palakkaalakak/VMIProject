import base64
import hashlib

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from vmi.accounts import Accounts
from vmi.api.app import app
from vmi.config import Settings
from vmi.data.cache import TTLCache

pytestmark = pytest.mark.with_login


def test_signup_isolation_admin_challenge_and_session_revocation(tmp_path, monkeypatch):
    manager = Accounts(Settings(data_dir=tmp_path, admin_password="test-first-pass", admin_second_password="test-second-pass"))
    monkeypatch.setitem(app.state._state, "accounts", manager)
    alice, bob, admin = [TestClient(app) for _ in range(3)]
    credentials = {"username": "Alice", "password": "random-member-pass"}
    assert alice.get("/api/portfolios").status_code == 401
    assert alice.get("/api/ready").json()["ok"]
    assert alice.post("/api/auth/register", json=credentials, headers={"Origin": "https://unrelated.test"}).status_code == 403
    created = alice.post("/api/auth/register", json=credentials)
    assert created.status_code == 201 and "HttpOnly" in created.headers["set-cookie"]
    assert credentials["password"] not in (tmp_path / "accounts/alice.json").read_text()
    assert alice.post("/api/portfolios", json={"name": "Alice private portfolio"}).status_code == 200
    assert bob.post("/api/auth/register", json={**credentials, "username": "bob"}).status_code == 201
    assert not any(p["name"] == "Alice private portfolio" for p in bob.get("/api/portfolios").json())
    assert bob.get("/api/auth/members").status_code == 403
    assert bob.put("/api/settings", json={}).status_code == 403
    assert admin.post("/api/auth/login", json={"username": "admin", "password": "test-first-pass"}).status_code == 401
    challenge = admin.post("/api/auth/admin-challenge", json={"password": "test-first-pass"}).json()["challenge"]
    assert admin.get("/api/auth/me").status_code == 401
    second = {"challenge": challenge, "password": "test-second-pass"}
    assert admin.post("/api/auth/admin-login", json=second).json()["admin"] is True
    assert admin.post("/api/auth/admin-login", json=second).status_code == 401
    assert admin.post("/api/auth/workspace/alice").json()["workspace"] == "alice"
    assert any(p["name"] == "Alice private portfolio" for p in admin.get("/api/portfolios").json())
    assert admin.patch("/api/auth/members/alice", json={"enabled": False}).status_code == 200
    assert alice.get("/api/portfolios").status_code == 401
    assert alice.post("/api/auth/login", json=credentials).status_code == 401
    assert bob.post("/api/auth/logout").status_code == 200
    assert bob.get("/api/portfolios").status_code == 401


def test_private_backup_and_shared_cache_round_trip(tmp_path, monkeypatch):
    from vmi.data import cache
    from vmi.api import accounts as auth

    files = {}
    visibility = ["private"]

    def remote(req):
        parts = req.url.path.split("/contents/backups/vmi/v1/", 1)
        if len(parts) == 1:
            return httpx.Response(200, json={"visibility": visibility[0]})
        path = parts[1]
        if "/" not in path:
            rows = [{"type": "file", "name": name.split("/")[1], "sha": sha} for name, (sha, _body) in files.items() if name.startswith(path + "/")]
            return httpx.Response(200, json=rows) if rows else httpx.Response(404)
        if req.method == "PUT":
            import json
            data = json.loads(req.content)
            assert data["branch"] == "main"
            assert data.get("sha") == files.get(path, (None,))[0]
            body = base64.b64decode(data["content"])
            sha = hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest()
            files[path] = sha, body
            return httpx.Response(200, json={"content": {"sha": sha}})
        assert req.headers["accept"] == "application/vnd.github.raw+json"
        return httpx.Response(200, content=files[path][1])

    def server(root):
        accounts = Accounts(Settings(data_dir=root, github_token="test-token", backup_key=key, github_backup_repo="test/private"))
        accounts.github.client = httpx.Client(base_url=accounts.github.client.base_url, transport=httpx.MockTransport(remote))
        return accounts

    key = Fernet.generate_key().decode()
    a = server(tmp_path / "a")
    monkeypatch.setitem(app.state._state, "accounts", a)
    client = TestClient(app)
    credentials = {"username": "alice", "password": "member-secret"}
    assert client.post("/api/auth/register", json=credentials).status_code == 201
    assert client.post("/api/portfolios", json={"name": "My backed-up portfolio"}).status_code == 200
    cache.get_cache().set("fund:merged:v11:ABC", {"value": 42})
    cache.get_cache().set("wlcompact:alice:ABC", {"secret": True})
    a.sync()
    assert a.sync_error is None and a.last_sync
    assert all(b"member-secret" not in body for _, body in files.values())
    assert "accounts/alice.fernet" in files
    initial = files.copy()
    a.sync()
    assert files == initial

    b = server(tmp_path / "b")
    monkeypatch.setitem(app.state._state, "accounts", b)
    monkeypatch.setattr(cache, "_cache", TTLCache(tmp_path / "second-cache.sqlite"))
    other = TestClient(app)
    assert other.post("/api/auth/login", json=credentials).status_code == 200
    assert any(p["name"] == "My backed-up portfolio" for p in other.get("/api/portfolios").json())
    b.sync()
    assert cache.get_cache().get("fund:merged:v11:ABC") == {"value": 42}
    assert cache.get_cache().get("wlcompact:alice:ABC") is None
    assert auth.COOKIE in other.cookies

    visibility[0] = "public"
    b.github._verified = 0
    with pytest.raises(RuntimeError, match="private"):
        b.github.files("accounts")
