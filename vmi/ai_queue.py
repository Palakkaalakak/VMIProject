"""One-at-a-time background queue for AI runs. Jobs outlive the browser tab; results are saved in data/ai/queue.json.

A safety stop pauses the queue (never a tight retry loop); it resumes after a cooldown once the readings are fine."""
from __future__ import annotations

import json
import threading
import time
import uuid
from collections import defaultdict
from contextvars import ContextVar, copy_context
from urllib.parse import urlparse

from vmi import ai_runtime, ai_settings
from vmi.workspaces import workspace

COOLDOWN_SECONDS = 300
MAX_COOLDOWN_SECONDS = 1800
KEEP_FINISHED = 200
ACTIVE = ("queued", "running")

_lock = threading.RLock()
_wake = threading.Event()
_jobs: list[dict] | None = None
_calls: dict = {}                  # job id -> (context, function); never saved
_state = {"paused": "", "resume_at": 0.0, "cooldown": COOLDOWN_SECONDS, "cancel": False, "worker": None}


class Cancelled(RuntimeError):
    pass


def _path():
    return ai_runtime.ai_dir() / "queue.json"


def _load() -> list[dict]:
    global _jobs
    if _jobs is None:
        try:
            _jobs = json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _jobs = []
        for job in _jobs:             # never restart AI work by itself after a restart (or a crash of the PC)
            if job["status"] in ACTIVE:
                job.update(status="cancelled", error="The app restarted before this finished. Queue it again.")
    return _jobs


def _save() -> None:
    done = [j for j in _jobs if j["status"] not in ACTIVE]
    for job in done[:-KEEP_FINISHED]:
        _jobs.remove(job)
    try:
        _path().parent.mkdir(parents=True, exist_ok=True)
        tmp = _path().with_suffix(".tmp")
        tmp.write_text(json.dumps(_jobs, default=str), encoding="utf-8")
        tmp.replace(_path())
    except OSError:
        pass


def _owner() -> str:
    return str(workspace.get() or "")


def busy() -> bool:
    with _lock:
        return any(j["status"] in ACTIVE for j in _jobs or [])


_current: ContextVar[dict | None] = ContextVar("vmi_ai_job", default=None)
MAX_STEPS = 60
TOOL_STEPS = {"web_search": "Searching the web: {query}", "read_page": "Reading {site}", "app_analysis": "Calculating the app analysis {ticker}",
              "analysis": "Analysing {ticker}", "compare": "Calculating returns and drawdown {symbols}", "calculate": "Calculating",
              "course": "Searching the course: {topic}"}


def reporter():
    """A `say(text)` bound to the job running here, safe to hand to helper threads. Does nothing outside a queued job."""
    job = _current.get()

    def say(text: str) -> None:
        if job is not None:
            with _lock:
                job["steps"] = (job.get("steps", []) + [text])[-MAX_STEPS:]
                job["live"] = ""
    return say


def note(text: str) -> None:
    reporter()(text)


def live(text: str) -> None:
    """A changing detail of the current step (not logged)."""
    if (job := _current.get()) is not None:
        job["live"] = text


def tool_reporter():
    """An `on_tool(name, args)` callback that logs the call in plain English."""
    say = reporter()

    def on_tool(name: str, args) -> None:
        args = args if isinstance(args, dict) else {}
        fields = defaultdict(str, {k: ", ".join(map(str, v)) if isinstance(v, list) else str(v) for k, v in args.items()})
        fields["site"] = urlparse(fields["url"]).netloc or "a page"
        template = TOOL_STEPS.get(name, "Using the " + name.replace("_", " ") + " tool {ticker}")
        say(template.format_map(fields).strip(" :")[:160])
    return on_tool


def _run(job: dict, call):
    _current.set(job)
    return call()


def check_cancel() -> None:
    """Called before every model request, so a cancelled run stops at its next step."""
    if _state["cancel"] and threading.current_thread() is _state["worker"]:
        raise Cancelled("Cancelled.")


def submit(kind: str, label: str, call) -> dict:
    with _lock:
        job = {"id": uuid.uuid4().hex[:12], "owner": _owner(), "kind": kind, "label": label, "status": "queued",
               "created": time.time(), "result": None, "error": ""}
        _load().append(job)
        _calls[job["id"]] = (copy_context(), call)
        _save()
        if _state["worker"] is None or not _state["worker"].is_alive():
            _state["worker"] = threading.Thread(target=_work, daemon=True, name="vmi-ai-queue")
            _state["worker"].start()
    _wake.set()
    return job


def listing() -> dict:
    """This account's jobs without their results, oldest first."""
    with _lock:
        jobs = [{k: v for k, v in j.items() if k not in ("result", "owner")} for j in _load() if j["owner"] == _owner()]
        return {"paused": _state["paused"], "resume_at": _state["resume_at"], "jobs": jobs}


def get(job_id: str) -> dict | None:
    with _lock:
        job = next((j for j in _load() if j["id"] == job_id and j["owner"] == _owner()), None)
        if job is None:
            return None
        active = [j for j in _jobs if j["status"] in ACTIVE]
        return {**job, "paused": _state["paused"], "resume_at": _state["resume_at"],
                "position": active.index(job) if job in active else 0,
                "elapsed": int(time.time() - job.get("started", job["created"]))}


def cancel(job_id: str | None = None) -> None:
    """Cancel one job, or all of this account's jobs when no id is given."""
    with _lock:
        for job in _load():
            if job["owner"] == _owner() and job["status"] in ACTIVE and job_id in (None, job["id"]):
                if job["status"] == "running":
                    _state["cancel"] = True
                job.update(status="cancelled", error="Cancelled.")
                _calls.pop(job["id"], None)
        if not busy():
            _state.update(paused="", resume_at=0.0, cooldown=COOLDOWN_SECONDS)
        _save()
    _wake.set()


def _safety_reason(exc: BaseException | None, started: float) -> str:
    if ai_runtime._server["tripped_at"] > started:
        return ai_runtime._server["tripped"]
    while exc is not None:
        if isinstance(exc, ai_runtime.SafetyBlocked):
            return str(exc)
        exc = exc.__cause__ or exc.__context__
    return ""


def _step() -> bool:
    """Run the next job. False when there is nothing to do right now."""
    with _lock:
        job = next((j for j in _load() if j["status"] == "queued"), None)
        if job is None or time.time() < _state["resume_at"]:
            return False
    if _state["paused"] and (why := ai_runtime._danger(ai_settings.load())):
        _state.update(paused=why, resume_at=time.time() + _state["cooldown"])
        return False
    with _lock:
        if job["status"] != "queued":
            return True
        job.update(status="running", started=time.time(), steps=job.get("steps", []))
        context, call = _calls[job["id"]]
        _state.update(paused="", resume_at=0.0, cancel=False)
        _save()
    started, result, error = time.time(), None, None
    try:
        result = context.copy().run(_run, job, call)
    except Exception as exc:
        error = exc
    with _lock:
        if job["status"] == "running":          # not cancelled meanwhile
            why = _safety_reason(error, started) if error else ""
            if why:
                job["status"] = "queued"
                _state.update(paused=why, resume_at=time.time() + _state["cooldown"],
                              cooldown=min(MAX_COOLDOWN_SECONDS, _state["cooldown"] * 2))
            else:
                job.update(status="failed" if error else "done", result=result,
                           error=str(getattr(error, "detail", error)) if error else "")
                _state["cooldown"] = COOLDOWN_SECONDS
                _calls.pop(job["id"], None)
            _save()
    return True


def _work() -> None:
    while True:
        _wake.clear()
        if not _step():
            _wake.wait(max(1.0, _state["resume_at"] - time.time()) if _state["resume_at"] > time.time() else 30)
