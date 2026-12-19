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


@pytest.fixture
def remote_repo(monkeypatch):
    import json
    from threading import Lock
    from vmi.github_sync import GitHub

    files, visibility, lock = {}, ["private"], Lock()

    def remote(req):
        token = req.headers["authorization"].removeprefix("Bearer ")
        parts = req.url.path.split("/contents/backups/vmi/v1/", 1)
        if len(parts) == 1:
            assert req.url.path == "/repos/Palakkaalakak/VMIProject"
            if token == "test_invalid":
                return httpx.Response(401)
            if token == "test_no_repo_access":
                return httpx.Response(404)
            if token == "test_rate_limited":
                return httpx.Response(403, headers={"x-ratelimit-remaining": "0"})
            if token == "test_outage":
                return httpx.Response(503)
            if token == "test_timeout":
                raise httpx.ReadTimeout("Fake network error for test_timeout", request=req)
            return httpx.Response(200, json={"visibility": visibility[0]})
        if token == "test_expired_after_lookup":
            return httpx.Response(401)
        if token == "test_metadata_only":
            return httpx.Response(403)
        path = parts[1]
        with lock:
            if "/" not in path:
                rows = [{"type": "file", "name": name.split("/")[1], "sha": sha}
                        for name, (sha, _body) in files.items() if name.startswith(path + "/")]
                return httpx.Response(200, json=rows) if rows else httpx.Response(404)
            if req.method == "PUT":
                data = json.loads(req.content)
                assert data["branch"] == "main"
                if data.get("sha") != files.get(path, (None,))[0]:
                    return httpx.Response(422)
                body = base64.b64decode(data["content"])
                sha = hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest()
                files[path] = sha, body
                return httpx.Response(200, json={"content": {"sha": sha}})
            if path not in files:
                return httpx.Response(404)
            sha, body = files[path]
            if req.headers["accept"] == "application/vnd.github.raw+json":
                return httpx.Response(200, content=body)
            return httpx.Response(200, json={"sha": sha, "content": base64.b64encode(body).decode()})

    real_init = GitHub.__init__

    def init(github, *args):
        real_init(github, *args)
        base_url, headers = github.client.base_url, github.client.headers
        github.client.close()
        github.client = httpx.Client(base_url=base_url, headers=headers, transport=httpx.MockTransport(remote))

    monkeypatch.setattr(GitHub, "__init__", init)
    return files, visibility


def setup_body():
    return {"token": "test_token", "recovery_key": Fernet.generate_key().decode(),
            "password": "test-first-pass", "second_password": "test-second-pass"}


def local_client(manager, monkeypatch):
    monkeypatch.setitem(app.state._state, "accounts", manager)
    return TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50001))


@pytest.mark.parametrize(("token", "status", "message"), [
    ("test_invalid", 401, "ERROR: GitHub token invalid or expired"),
    ("test_expired_after_lookup", 401, "ERROR: GitHub token invalid or expired"),
    ("test_no_repo_access", 403, "GitHub repository access denied"),
    ("test_metadata_only", 403, "Contents: Read and write"),
    ("test_rate_limited", 429, "GitHub is rate-limiting requests"),
    ("test_outage", 503, "GitHub is temporarily unavailable"),
    ("test_timeout", 503, "Could not reach GitHub"),
    ("Bearer test_token", 422, "ERROR: Invalid GitHub token format"),
    ('"test_token"', 422, "ERROR: Invalid GitHub token format"),
])
def test_setup_reports_token_errors_without_echoing_token(tmp_path, monkeypatch, remote_repo, token, status, message):
    manager = Accounts(Settings(data_dir=tmp_path))
    client = local_client(manager, monkeypatch)
    response = client.post("/api/auth/setup/check", json={"token": token})
    assert response.status_code == status
    assert message in response.json()["detail"]
    assert "test_" not in response.json()["detail"]
    assert not manager.connection_file.exists()


def test_sync_reports_rejected_token_once_and_recovers_after_reconnect(tmp_path, monkeypatch, remote_repo, caplog):
    manager = Accounts(Settings(data_dir=tmp_path))
    client = local_client(manager, monkeypatch)
    setup = setup_body()
    assert client.post("/api/auth/setup/admin", json=setup).status_code == 201
    manager.github.client.headers["Authorization"] = "Bearer test_expired_after_lookup"

    manager.sync()
    manager.sync()
    assert manager.sync_error.startswith("ERROR: GitHub token invalid or expired")
    assert caplog.text.count("ERROR: GitHub token invalid or expired") == 1
    assert "test_expired_after_lookup" not in caplog.text
    assert "Fundamentals sync failed" not in caplog.text
    assert client.get("/api/auth/me").status_code == 200
    assert client.get("/api/auth/members").json()["detail"] == manager.sync_error

    assert client.post("/api/auth/setup/join", json={
        "token": "github_pat_test_replacement", "recovery_key": setup["recovery_key"],
    }).status_code == 200
    manager.sync()
    assert manager.sync_error is None and manager.last_sync


def test_signup_isolation_admin_challenge_and_session_revocation(tmp_path, monkeypatch, remote_repo):
    manager = Accounts(Settings(data_dir=tmp_path))
    alice, bob, admin = [local_client(manager, monkeypatch) for _ in range(3)]
    setup = setup_body()
    assert admin.post("/api/auth/setup/admin", json=setup).status_code == 201
    assert admin.post("/api/auth/logout").status_code == 200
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


def test_admin_can_close_signup_for_all_connected_installations(tmp_path, monkeypatch, remote_repo):
    primary = Accounts(Settings(data_dir=tmp_path / "primary"))
    admin, alice, anonymous = [local_client(primary, monkeypatch) for _ in range(3)]
    body = setup_body()
    assert admin.post("/api/auth/setup/admin", json=body).status_code == 201
    credentials = {"username": "alice", "password": "existing-member-pass"}
    assert alice.post("/api/auth/register", json=credentials).status_code == 201
    policy = "/api/auth/signup-policy"
    assert anonymous.put(policy, json={"enabled": False}).status_code == 401
    assert alice.put(policy, json={"enabled": False}).status_code == 403
    assert admin.put(policy, json={"enabled": False}).json() == {"signup_enabled": False}
    assert admin.get("/api/auth/members").json()["signup_enabled"] is False
    assert alice.get("/api/auth/me").status_code == 200
    replica = Accounts(Settings(data_dir=tmp_path / "replica"))
    replica.join(body["token"], body["recovery_key"])
    guest = local_client(replica, monkeypatch)
    assert guest.get("/api/auth/setup").json()["signup_enabled"] is False
    bob = {**credentials, "username": "bob"}
    assert guest.post("/api/auth/register", json=bob).status_code == 403
    assert guest.post("/api/auth/login", json=credentials).status_code == 200
    assert primary.set_signup_enabled(True) is True
    assert guest.get("/api/auth/setup").json()["signup_enabled"] is True
    assert guest.post("/api/auth/register", json=bob).status_code == 201


def test_rename_portfolio_and_watchlist_preserves_links_and_is_workspace_scoped(tmp_path, monkeypatch, remote_repo):
    manager = Accounts(Settings(data_dir=tmp_path))
    admin, alice, bob = [local_client(manager, monkeypatch) for _ in range(3)]
    assert admin.post("/api/auth/setup/admin", json=setup_body()).status_code == 201
    for client, name in ((alice, "alice"), (bob, "bob")):
        assert client.post("/api/auth/register", json={"username": name, "password": "test-member-pass"}).status_code == 201
    wid = alice.post("/api/watchlists", json={"name": "Original watchlist"}).json()["id"]
    pid = alice.post("/api/portfolios", json={"name": "Original portfolio", "watchlist_id": wid}).json()["id"]
    assert alice.post(f"/api/watchlists/{wid}/items", json={"symbol": "AAA", "supports": [100]}).status_code == 200
    for route, ident, new_name in [("watchlists", wid, "Renamed watchlist"), ("portfolios", pid, "Renamed portfolio")]:
        url = f"/api/{route}/{ident}"
        assert bob.patch(url, json={"name": "Not mine"}).status_code == 404
        assert alice.patch(url, json={"name": "  "}).status_code == 400
        renamed = alice.patch(url, json={"name": f" {new_name} "})
        assert renamed.status_code == 200 and renamed.json()["id"] == ident and renamed.json()["name"] == new_name
        assert alice.post(f"/api/{route}", json={"name": "Already used"}).status_code == 200
        assert alice.patch(url, json={"name": "Already used"}).status_code == 400
    assert alice.get(f"/api/watchlists/{wid}").json()["items"][0]["symbol"] == "AAA"
    portfolio = next(p for p in alice.get("/api/portfolios").json() if p["id"] == pid)
    assert portfolio["settings"]["watchlist_id"] == wid


@pytest.mark.parametrize("repo_visibility", ["private", "public"])
def test_encrypted_backup_and_shared_cache_round_trip(tmp_path, monkeypatch, remote_repo, repo_visibility):
    from vmi.data import cache
    from vmi.api import accounts as auth

    files, visibility = remote_repo
    visibility[0] = repo_visibility
    setup = setup_body()
    a = Accounts(Settings(data_dir=tmp_path / "a"))
    client = local_client(a, monkeypatch)
    check = client.post("/api/auth/setup/check", json={"token": setup["token"]})
    assert check.status_code == 200 and check.json() == {"admin_exists": False}
    assert client.post("/api/auth/setup/admin", json=setup).status_code == 201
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

    b = Accounts(Settings(data_dir=tmp_path / "b"))
    monkeypatch.setattr(cache, "_cache", TTLCache(tmp_path / "second-cache.sqlite"))
    other = local_client(b, monkeypatch)
    assert other.post("/api/auth/setup/join", json={"token": setup["token"], "recovery_key": setup["recovery_key"]}).status_code == 200
    assert other.post("/api/auth/login", json=credentials).status_code == 200
    assert any(p["name"] == "My backed-up portfolio" for p in other.get("/api/portfolios").json())
    b.sync()
    assert cache.get_cache().get("fund:merged:v11:ABC") == {"value": 42}
    assert cache.get_cache().get("wlcompact:alice:ABC") is None
    assert auth.COOKIE in other.cookies

    a.manage("alice", enabled=False)
    b.sync()
    assert other.get("/api/portfolios").status_code == 401
    assert other.post("/api/auth/login", json=credentials).status_code == 401


def test_first_setup_is_global_and_race_safe(tmp_path, monkeypatch, remote_repo):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from vmi.account_setup import ADMIN_ENTRY
    from vmi.github_sync import GitHub

    files, _ = remote_repo
    first, second = [Accounts(Settings(data_dir=tmp_path / name)) for name in ("first", "second")]
    setups = [setup_body(), setup_body()]
    original = GitHub.entry
    barrier = Barrier(2)

    def entry(github, path):
        result = original(github, path)
        if path == ADMIN_ENTRY and result is None:
            barrier.wait(timeout=5)
        return result

    def enroll(args):
        service, data = args
        try:
            service.enroll_admin(data["token"], data["recovery_key"], data["password"], data["second_password"])
            return True
        except RuntimeError as exc:
            assert "another installation" in str(exc)
            return False

    with monkeypatch.context() as patch:
        patch.setattr(GitHub, "entry", entry)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(enroll, zip((first, second), setups)))
    assert results.count(True) == 1
    assert set(files) == {ADMIN_ENTRY}
    winner = setups[results.index(True)]
    other = second if results[0] else first
    assert not other.connection_file.exists()
    assert other.check_setup(winner["token"]) == {"admin_exists": True}
    with pytest.raises(ValueError, match="recovery key"):
        other.join(winner["token"], Fernet.generate_key().decode())
    other.join(winner["token"], winner["recovery_key"])
    restarted = Accounts(other.config)
    assert restarted.admin_login(restarted.challenge(winner["password"]), winner["second_password"])
    assert winner["password"].encode() not in files[ADMIN_ENTRY][1]
    assert winner["recovery_key"].encode() not in files[ADMIN_ENTRY][1]


def test_targeted_admin_session_copy_and_ledger_override(tmp_path, monkeypatch, remote_repo):
    import gzip
    import json

    manager = Accounts(Settings(data_dir=tmp_path))
    alice, bob, admin = [local_client(manager, monkeypatch) for _ in range(3)]
    setup = setup_body()
    assert admin.post("/api/auth/setup/admin", json=setup).status_code == 201
    assert admin.post("/api/auth/logout").status_code == 200
    for client, name in ((alice, "alice"), (bob, "bob")):
        assert client.post("/api/auth/register", json={"username": name, "password": f"{name}-secret"}).status_code == 201
        assert client.post("/api/portfolios", json={"name": f"{name}-portfolio"}).status_code == 200
    pid = next(p["id"] for p in alice.get("/api/portfolios").json() if p["name"] == "alice-portfolio")
    trade = {"symbol": "ABC", "side": "BUY", "qty": 2, "price": 10, "reason": "paper history"}
    assert alice.post(f"/api/portfolios/{pid}/ledger", json={**trade, "allow_negative_cash": True}).status_code == 403
    assert alice.post(f"/api/portfolios/{pid}/ledger", json=trade).status_code == 200
    correction = {"amount": 50, "reason": "correct opening balance"}
    assert alice.put(f"/api/portfolios/{pid}/starting-cash", json=correction).status_code == 403
    copy = {"source": "alice", "destination": "bob", "confirm_destination": "bob", "reason": "paper template"}
    assert alice.post("/api/auth/workspace-copy", json=copy).status_code == 403
    assert admin.post("/api/auth/login", json={"username": "alice", "password": setup["password"]}).status_code == 401
    first = {"username": "alice", "password": setup["password"]}
    start = admin.post("/api/auth/admin-challenge", json=first)
    assert start.status_code == 200 and admin.get("/api/auth/me").status_code == 401
    second = {"challenge": start.json()["challenge"], "password": setup["second_password"]}
    assert admin.post("/api/auth/admin-login", json=second).json() == {"username": "admin", "workspace": "alice", "admin": True}
    assert admin.get("/api/auth/me").json()["workspace"] == "alice"
    assert admin.post("/api/auth/admin-login", json=second).status_code == 401
    cash_url = f"/api/portfolios/{pid}/starting-cash"
    assert admin.put(cash_url, json={**correction, "amount": 5}).status_code == 400
    assert admin.put(cash_url, json=correction).json() == {"cash": 30, "starting_cash": 50}
    assert any(a["action"] == "starting_cash" for a in alice.get(f"/api/portfolios/{pid}/audit").json())
    assert admin.post("/api/auth/workspace-copy", json={**copy, "confirm_destination": "alice"}).status_code == 400
    copied = admin.post("/api/auth/workspace-copy", json=copy)
    assert copied.status_code == 200, copied.text
    checkpoint = manager.root / "workspace-copies" / f"{copied.json()['operation']}.fernet"
    saved = json.loads(gzip.decompress(manager.cipher.decrypt(checkpoint.read_bytes())))
    assert saved["destination"] == "bob" and saved["previous_db"] and saved["reason"] == "paper template"
    assert bob.get("/api/portfolios").status_code == 401
    assert bob.post("/api/auth/login", json={"username": "bob", "password": "bob-secret"}).status_code == 200
    assert bob.get("/api/auth/me").json() == {"username": "bob", "workspace": "bob", "admin": False}
    portfolios = {p["name"] for p in bob.get("/api/portfolios").json()}
    assert "alice-portfolio" in portfolios and "bob-portfolio" not in portfolios
    assert bob.get(f"/api/portfolios/{pid}/verify").json()["cash_replay"] == 30

    base = f"/api/portfolios/{pid}"
    fill = admin.get(base + "/trades").json()[0]
    assert "undo_token" not in alice.get(base + "/trades").json()[0]
    assert admin.get(base + "/ledger").json()[0]["undo_token"] == fill["undo_token"]
    undo = f"{base}/trades/{fill['id']}/undo"
    payload = {"token": fill["undo_token"], "reason": "wrong workspace order"}
    assert alice.post(undo, json=payload).status_code == 403
    assert admin.post(undo, json={**payload, "reason": "   "}).status_code == 400
    assert admin.post(f"/api/portfolios/{pid + 100}/trades/{fill['id']}/undo", json=payload).status_code == 400
    assert admin.post(undo, json=payload).json() == {"trade_id": fill["id"], "cash": 50}
    assert alice.get(base + "/ledger").json() == []
    assert bob.get(base + "/ledger").json()[0]["id"] == fill["id"]
    assert admin.post(undo, json=payload).status_code == 400


def test_ai_chats_sync_encrypted_across_installations_with_revision_and_scope(tmp_path, monkeypatch, remote_repo):
    from vmi.api.accounts import COOKIE

    files, _ = remote_repo
    one = Accounts(Settings(data_dir=tmp_path / "one"))
    first = local_client(one, monkeypatch)
    setup = setup_body()
    assert first.get("/api/ai/chats").status_code == 401
    assert first.post("/api/auth/setup/admin", json=setup).status_code == 201
    path = "/api/ai/chats"
    transcript = {"turns": [{"question": "Private valuation question", "answer": "Detailed reply", "model": "test-local",
                             "lookups": [{"section": "analysis", "ticker": "AAPL"}]}]}
    saved = first.post(path, json=transcript)
    assert saved.status_code == 201, saved.text
    saved = saved.json()
    chat_path = f"{path}/{saved['id']}"
    encrypted = next(payload for name, (_, payload) in files.items() if name.startswith("chats/"))
    assert b"Private valuation question" not in encrypted
    assert b"Private valuation question" in one.cipher.decrypt(encrypted)

    two = Accounts(Settings(data_dir=tmp_path / "two"))
    two.join(setup["token"], setup["recovery_key"])
    second = local_client(two, monkeypatch)
    second.cookies.set(COOKIE, two.issue("admin"))
    listed = second.get(path).json()
    assert listed[0]["id"] == saved["id"] and "turns" not in listed[0]
    assert second.get(chat_path).json()["turns"] == transcript["turns"]
    updated = second.put(chat_path, json={**transcript, "revision": saved["revision"]}).json()
    assert updated["revision"] != saved["revision"]
    assert second.put(chat_path, json={**transcript, "revision": saved["revision"]}).status_code == 409
    for actor, workspace in [("member", "member"), ("admin", "member")]:
        second.cookies.set(COOKIE, two.issue(actor, workspace))
        assert second.get(path).json() == []
        assert second.get(chat_path).status_code == 404
        assert second.delete(chat_path, params={"revision": updated["revision"]}).status_code == 404

    second.cookies.set(COOKIE, two.issue("admin"))
    two.github.client.headers["Authorization"] = "Bearer test_expired_after_lookup"
    assert second.get(path).status_code == 503
    assert second.get("/api/auth/me").status_code == 200
    two.github.client.headers["Authorization"] = "Bearer test_token"
    assert second.delete(chat_path, params={"revision": updated["revision"]}).status_code == 204
    assert second.get(path).json() == []
