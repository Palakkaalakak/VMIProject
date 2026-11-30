"""Session endpoints and the admission boundary for the local FastAPI service."""

from starlette.concurrency import run_in_threadpool

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from vmi.accounts import ADMIN, username
from vmi.workspaces import workspace

router = APIRouter(prefix="/api/auth")
COOKIE = "vmi_session"
PUBLIC = {("POST", "/api/auth/login"), ("POST", "/api/auth/register"), ("POST", "/api/auth/admin-challenge"), ("POST", "/api/auth/admin-login")}
GLOBAL_WRITES = {"/api/settings", "/api/mode", "/api/ai/settings", "/api/ai/download", "/api/ai/model"}


def accounts(request: Request):
    return request.app.state.accounts


def protected_path(path: str):
    return path == "/api" or path.startswith("/api/") or path in {"/docs", "/redoc", "/openapi.json"}


def require_admin(request: Request):
    if not getattr(request.state, "admin", False):
        raise HTTPException(403, "Administrator access required.")


async def admit(request: Request, call_next):
    path, method = request.url.path.rstrip("/"), request.method
    if (path == "/api/ready" and method == "GET") or not protected_path(path):
        return await call_next(request)
    expected_origin = str(request.base_url).rstrip("/")
    if method not in {"GET", "HEAD", "OPTIONS"} and (
        request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
        or request.headers.get("origin", expected_origin) != expected_origin
    ):
        return JSONResponse({"detail": "Requests must come from this VMI site."}, 403)
    if not hasattr(request.app.state, "accounts"):
        return JSONResponse({"detail": "The account service is not ready."}, 503)
    service = accounts(request)
    cookie = request.cookies.get(COOKIE, "")
    login = await run_in_threadpool(service.session, cookie) if cookie else None
    if not login and (method, path) not in PUBLIC:
        return JSONResponse({"detail": "Sign in to VMI first."}, 401)
    request.state.login = login
    request.state.admin = bool(login and login.name == ADMIN)
    if login and not request.state.admin and method not in {"GET", "HEAD", "OPTIONS"} and path in GLOBAL_WRITES:
        return JSONResponse({"detail": "Administrator access required."}, 403)
    scope = workspace.set(service.db(login.workspace) if login else None)
    try:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        workspace.reset(scope)


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class AdminPassword(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class Verify(AdminPassword):
    challenge: str = Field(max_length=128)


class MemberUpdate(BaseModel):
    enabled: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)


def _throttle(request: Request):
    if not accounts(request).attempt(request.client.host if request.client else "local"):
        raise HTTPException(429, "Too many sign-in attempts. Try again in a minute.")


def _session(request: Request, response: Response, name: str):
    service = accounts(request)
    _prepare_workspace(service, name)
    service.logout(request.cookies.get(COOKIE, ""))
    response.set_cookie(COOKIE, service.issue(name), httponly=True, samesite="strict", secure=request.url.scheme == "https")
    return {"username": name, "admin": name == ADMIN, "workspace": name}


def _prepare_workspace(service, name):
    from vmi.paper.engine import ensure_default_portfolios

    with service.lock:
        token = workspace.set(service.db(name))
        try:
            ensure_default_portfolios()
        finally:
            workspace.reset(token)


@router.post("/login")
def login(body: Credentials, request: Request, response: Response):
    _throttle(request)
    name = username(body.username)
    service = accounts(request)
    with service.lock:
        if service.login(name, body.password):
            return _session(request, response, name)
    raise HTTPException(401, "Incorrect username or password, or account disabled.")


@router.post("/admin-challenge")
def admin_challenge(body: AdminPassword, request: Request):
    _throttle(request)
    if challenge := accounts(request).challenge(body.password):
        return {"challenge": challenge}
    raise HTTPException(401, "Administrator sign-in failed.")


@router.post("/admin-login")
def verify(body: Verify, request: Request, response: Response):
    _throttle(request)
    if not accounts(request).admin_login(body.challenge, body.password):
        raise HTTPException(401, "Incorrect second password or expired challenge. Sign in again.")
    return _session(request, response, ADMIN)


@router.post("/register", status_code=201)
def register(body: Credentials, request: Request, response: Response):
    _throttle(request)
    if not accounts(request).config.signup_enabled:
        raise HTTPException(403, "New account registration is closed.")
    name = username(body.username)
    accounts(request).register(name, body.password)
    return _session(request, response, name)


@router.get("/me")
def me(request: Request):
    login = request.state.login
    return {"username": login.name, "admin": login.name == ADMIN, "workspace": login.workspace}


@router.post("/logout")
def logout(request: Request, response: Response):
    accounts(request).logout(request.cookies.get(COOKIE, ""))
    response.delete_cookie(COOKIE)
    return {"ok": True}


@router.get("/members")
def members(request: Request):
    require_admin(request)
    service = accounts(request)
    return {"members": service.directory(), "backup_enabled": bool(service.github), "last_sync": service.last_sync,
            "sync_error": service.sync_error}


@router.patch("/members/{name}")
def update_member(name: str, body: MemberUpdate, request: Request):
    require_admin(request)
    accounts(request).manage(username(name), **body.model_dump())
    return {"ok": True}


@router.post("/workspace/{name}")
def select_workspace(name: str, request: Request):
    require_admin(request)
    target = username(name)
    accounts(request).select(request.cookies.get(COOKIE, ""), target)
    return {"ok": True, "workspace": target}


@router.post("/sync")
def sync(request: Request):
    require_admin(request)
    service = accounts(request)
    service.sync()
    return {"backup_enabled": bool(service.github), "last_sync": service.last_sync, "sync_error": service.sync_error}
