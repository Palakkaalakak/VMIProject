"""Queue, research termination and answer guard, all with stubs."""
import threading

import pytest

from vmi import ai_pipeline, ai_queue, ai_runtime


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setattr(ai_queue, "_path", lambda: tmp_path / "queue.json")
    monkeypatch.setattr(ai_queue, "_jobs", None)
    monkeypatch.setattr(ai_queue, "_calls", {})
    monkeypatch.setattr(ai_queue, "_state", {**ai_queue._state, "worker": threading.current_thread(), "paused": "", "resume_at": 0.0})
    return ai_queue


def test_queue_runs_in_order_and_cancels(queue):
    a, b, c = (queue.submit("moat", n, lambda n=n: {"n": n}) for n in "abc")
    assert queue.busy()
    queue.cancel(b["id"])
    while queue._step():
        pass
    assert [queue.get(j["id"])["status"] for j in (a, b, c)] == ["done", "cancelled", "done"]
    assert queue.get(c["id"])["result"] == {"n": "c"} and not queue.busy()
    d = queue.submit("moat", "d", dict)
    queue.cancel()
    assert queue.get(d["id"])["status"] == "cancelled"


def test_safety_stop_pauses_instead_of_retrying(queue, monkeypatch):
    def blocked():
        raise ai_runtime.SafetyBlocked("GPU too hot")

    job = queue.submit("moat", "x", blocked)
    assert queue._step()
    assert queue.get(job["id"])["status"] == "queued" and queue.listing()["paused"] == "GPU too hot"
    assert not queue._step()                                  # cooling down
    queue._state["resume_at"] = 0
    monkeypatch.setattr(ai_runtime, "_danger", lambda limits: "still hot")
    assert not queue._step() and queue.listing()["paused"] == "still hot"


def test_research_reads_on_until_answered_or_out_of_sources(monkeypatch):
    results = [(f"t{i}", f"https://a.com/{i}", "") for i in range(7)]
    monkeypatch.setattr(ai_pipeline, "search", lambda *a: results)
    monkeypatch.setattr(ai_pipeline, "page_text", lambda url: "words " * 100)
    calls = []
    out = ai_pipeline.answer("Q?", "Acme", "A", lambda m, t: calls.append(1) or "UNKNOWN: x", pages=2)
    assert len(calls) == 4 and out == "UNKNOWN: x"
