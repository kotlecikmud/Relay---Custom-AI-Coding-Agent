import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

# Ensure repository root is in sys.path when running `python backend/main.py` directly
_repo_root = Path(__file__).resolve().parent.parent
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

# Make ANSI colors (uvicorn logs) render in the classic Windows console.
# Must run at module level so it also applies in the reloader's server process.
if os.name == "nt":
    try:
        from colorama import just_fix_windows_console

        just_fix_windows_console()
    except (ImportError, AttributeError):
        # colorama missing or older than 0.4.6: this trick enables ANSI processing too
        os.system("")

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
from backend.database.models import init_db
from backend.api.routes import router as api_router
from backend.api.sse import sse_manager
from backend.config.settings import settings


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Startup
    init_db()
    yield
    # Shutdown (nothing to clean up yet)


app = FastAPI(
    title="Autonomous Multi-Model AI Coding Agent",
    description="Local-first autonomous software development workstation",
    version="0.1.0",
    lifespan=lifespan,
)

# CORS middleware for local frontend development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include REST routes
app.include_router(api_router)

# SSE endpoint
@app.get("/events/{session_id}")
async def events_stream(session_id: str):
    return StreamingResponse(
        sse_manager.subscribe(session_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

# Serve Frontend static assets if built
frontend_dist = _repo_root / "frontend" / "dist"
if frontend_dist.exists():
    app.mount("/assets", StaticFiles(directory=str(frontend_dist / "assets")), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        # If static file exists, return it
        file_path = frontend_dist / full_path
        if file_path.is_file():
            return FileResponse(file_path)
        # Otherwise fallback to index.html for React Router / SPA
        return FileResponse(frontend_dist / "index.html")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "backend.main:app",
        host="127.0.0.1",
        port=8000,
        reload=True,
        # Only watch backend code, so writes to data/ (logs, DB, workspaces) don't trigger reloads
        reload_dirs=[str(_repo_root / "backend")],
    )
