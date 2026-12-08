from vmi import ai_queue


def test_steps_are_logged_for_the_running_job_only():
    job = {}

    def call():
        on_tool = ai_queue.tool_reporter()
        on_tool("web_search", {"query": "moat"})
        on_tool("read_page", {"url": "https://example.com/a"})

    from contextvars import copy_context
    copy_context().run(ai_queue._run, job, call)
    ai_queue.note("outside any job")
    assert job["steps"] == ["Searching the web: moat", "Reading example.com"]
