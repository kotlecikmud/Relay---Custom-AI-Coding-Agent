"""Lets the API ask the running uvicorn server to stop and make the process exit with a chosen code."""
from __future__ import annotations

from typing import Any, Optional

server: Optional[Any] = None   # uvicorn.Server, set by backend.main when it starts
exit_code: int = 0


def request_exit(code: int) -> bool:
    """Graceful shutdown (lifespan shutdown runs, Ghidra/REA are stopped); backend.main then exits with `code`."""
    global exit_code
    if server is None:
        return False
    exit_code = code
    server.should_exit = True
    return True
