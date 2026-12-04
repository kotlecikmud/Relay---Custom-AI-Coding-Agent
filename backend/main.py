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
from backend.api.bundle import router as bundle_router
from backend.api.updates import router as updates_router, auto_check_loop
from backend.updater import runtime as updater_runtime
from backend.updater.version import read_version
from backend.api.sse import sse_manager
from backend.config.settings import settings


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Startup
    init_db()
    import asyncio
    checker = asyncio.create_task(auto_check_loop())
    yield
    checker.cancel()
    # Stop Ghidra worker processes (JVMs) so none are left running after the server exits
    try:
        from backend.ghidra_bridge.manager import ghidra_manager
        await ghidra_manager.stop_all()
    except Exception:
        pass
    # Stop REA MCP server processes (node) so none are left running after the server exits
    try:
        from backend.rea_bridge.manager import rea_manager
        await rea_manager.stop_all()
    except Exception:
        pass


app = FastAPI(
    title="Autonomous Multi-Model AI Coding Agent",
    description="Local-first autonomous software development workstation",
    version=read_version(),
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
app.include_router(bundle_router)
app.include_router(updates_router)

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
if not frontend_dist.exists():
    frontend_dir = _repo_root / "frontend"
    if (frontend_dir / "package.json").exists():
        print("📦 Frontend build (dist/) not found. Attempting to build frontend via npm so it can be served through Uvicorn...")
        try:
            import subprocess
            node_modules = frontend_dir / "node_modules"
            if not node_modules.exists():
                print("Running `npm install` in frontend directory...")
                subprocess.run(["npm", "install"], cwd=str(frontend_dir), check=True, shell=(os.name == "nt"))
            print("Running `npm run build`...")
            subprocess.run(["npm", "run", "build"], cwd=str(frontend_dir), check=True, shell=(os.name == "nt"))
        except Exception as e:
            print(f"⚠️ Automatic frontend build failed: {e}")
            print("Please run `npm install` and `npm run build` inside the `frontend` directory manually.")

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
else:
    @app.get("/")
    def root_fallback():
        return {
            "message": "AI Coding Agent API is running.",
            "note": "Frontend static assets (frontend/dist) not found. Build frontend with 'npm run build' inside frontend/ to serve the UI through Uvicorn."
        }

if __name__ == "__main__":
    import socket
    import uvicorn
    from backend.config.settings import Settings

    settings = Settings()
    host = settings.app_host
    port = settings.app_port

    def get_local_ip() -> str:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.1)
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            try:
                hostname = socket.gethostname()
                ip = socket.gethostbyname(hostname)
                if ip and not ip.startswith("127."):
                    return ip
            except Exception:
                pass
            return "127.0.0.1"

    local_ip = get_local_ip()

    print("\n" + "=" * 64)
    print(f"  🚀 Relay {read_version()} - AI Coding Agent Server Starting...")
    print(f"  • Local:      http://localhost:{port}")
    print(f"  • Loopback:   http://127.0.0.1:{port}")
    if host == "0.0.0.0" or host == "":
        print(f"  • Network:    http://{local_ip}:{port}  (Accessible on local network)")
    else:
        print(f"  • Bind Host:  http://{host}:{port}")
    print("=" * 64 + "\n")

    if os.environ.get("RELAY_SUPERVISED") == "1":
        # Started by scripts/run_server.py: no auto-reload (files may change during an update) and the API can
        # stop the server gracefully, making this process exit with code 75 so the supervisor applies the update.
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port))
        updater_runtime.server = server
        server.run()
        sys.exit(updater_runtime.exit_code)
    else:
        uvicorn.run(
            "backend.main:app",
            host=host,
            port=port,
            reload=True,
            # Only watch backend code, so writes to data/ (logs, DB, workspaces) don't trigger reloads
            reload_dirs=[str(_repo_root / "backend")],
        )
