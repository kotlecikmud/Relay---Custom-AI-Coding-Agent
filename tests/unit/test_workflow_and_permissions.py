import pytest
import tempfile
import asyncio
from pathlib import Path
from httpx import AsyncClient, ASGITransport
from backend.main import app
from backend.database.models import init_db, SessionLocal
from backend.security.permissions import permission_manager
from backend.security.manager import security_manager

def setup_module():
    init_db()

@pytest.mark.asyncio
async def test_global_permission_system():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Reset to initial permissions: allowed=['git'], controlled=[]
        await client.post("/api/settings/permissions", json={
            "allowed": ["git"],
            "controlled": [],
        })

        res = await client.get("/api/settings/permissions")
        assert res.status_code == 200
        data = res.json()
        assert "git" in data["allowed"]
        assert len(data["controlled"]) == 0

        # Update permissions
        update_res = await client.post("/api/settings/permissions", json={
            "allowed": ["git", "python", "npm"],
            "controlled": ["rm", "docker"],
        })
        assert update_res.status_code == 200
        new_perms = update_res.json()
        assert "python" in new_perms["allowed"]
        assert "rm" in new_perms["controlled"]

        # Check DB direct evaluation
        db = SessionLocal()
        assert permission_manager.check_command_permission(db, "python") == "allowed"
        assert permission_manager.check_command_permission(db, "rm") == "requires_approval"
        # Unknown commands default to requiring approval
        assert permission_manager.check_command_permission(db, "cargo") == "requires_approval"
        db.close()

@pytest.mark.asyncio
async def test_security_boundary_harness():
    with tempfile.TemporaryDirectory() as tmpdir:
        workspace = Path(tmpdir).resolve()
        inner_script = workspace / "myscript.py"
        inner_script.write_text("print('inside')\n")

        with tempfile.TemporaryDirectory() as external_dir:
            ext_workspace = Path(external_dir).resolve()
            external_script = ext_workspace / "evil.py"
            external_script.write_text("print('external')\n")

            # 1. Inside script execution is allowed
            ok, err = security_manager.validate_command_security_boundary(workspace, "python myscript.py")
            assert ok is True
            assert err is None

            # 2. External script execution is blocked
            ok, err = security_manager.validate_command_security_boundary(workspace, f"python {external_script}")
            assert ok is False
            assert "outside working directory is blocked" in err

            # 3. Path traversal attempting to escape is blocked
            ok, err = security_manager.validate_command_security_boundary(workspace, "python ../evil.py")
            assert ok is False
            assert "Security violation" in err

            # 4. Pure system binary/interpreter call without external script is permitted
            ok, err = security_manager.validate_command_security_boundary(workspace, "python -V")
            assert ok is True

            # 5. Git command is permitted
            ok, err = security_manager.validate_command_security_boundary(workspace, "git status")
            assert ok is True

@pytest.mark.asyncio
async def test_interactive_planning_and_start_now():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            (workspace / "sample.py").write_text("print('test')\n")

            # Create project
            proj = (await client.post("/api/projects", json={
                "name": "Planning Test",
                "path": str(workspace),
            })).json()

            # Create session with Interactive Planning
            sess = (await client.post("/api/sessions", json={
                "project_id": proj["id"],
                "title": "Planning Session",
                "preprocessing_workflow": "Interactive Planning",
            })).json()

            # Post task
            msg_resp = await client.post(f"/api/sessions/{sess['id']}/messages", json={
                "content": "Plan feature implementation",
            })
            task_id = msg_resp.json()["task"]["id"]

            # Respond to git prompt (agree to initialize)
            await client.post(f"/api/tasks/{task_id}/git-init-response", json={"agree": True})

            # Wait briefly for planning phase
            await asyncio.sleep(0.1)

            # Trigger Start Now
            start_now_res = await client.post(f"/api/tasks/{task_id}/start-now")
            assert start_now_res.status_code == 200

            # Wait for completion
            await asyncio.sleep(0.5)
            detail = (await client.get(f"/api/sessions/{sess['id']}")).json()
            assert any(t["status"] == "Completed" for t in detail["tasks"])
