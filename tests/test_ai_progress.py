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


def test_streamed_reply_is_assembled():
    import io

    from vmi import ai_runtime

    raw = (b'data: {"choices":[{"delta":{"content":"Hi "}}]}\n\n'
           b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"a","function":{"name":"f","arguments":"{"}}]}}]}\n\n'
           b'data: {"choices":[{"delta":{"content":"there","tool_calls":[{"index":0,"function":{"arguments":"}"}}]},"finish_reason":"stop"}]}\n\n'
           b'data: [DONE]\n\n')
    reply = ai_runtime._read_reply(io.BytesIO(raw), ai_queue)
    assert reply["content"] == "Hi there" and reply["finish_reason"] == "stop"
    assert reply["tool_calls"][0]["function"] == {"name": "f", "arguments": "{}"}
