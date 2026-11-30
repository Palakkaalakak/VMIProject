"""Request/worker scope for data owned by a VMI account. None is the standalone CLI/test workspace."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context

workspace = ContextVar("workspace", default=None)


class WorkspaceExecutor(ThreadPoolExecutor):
    """Carry request scope into each thread instead of falling back to the legacy database."""

    def submit(self, fn, /, *args, **kwargs):
        return super().submit(copy_context().run, fn, *args, **kwargs)
