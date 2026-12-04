import pytest
import tempfile
import asyncio
from pathlib import Path
from fastapi.testclient import TestClient
from backend.main import app
from backend.database.models import init_db, SessionLocal, Task, Session

client = TestClient(app)

def setup_module():
    init_db()

@pytest.mark.asyncio
async def test_full_autonomous_coding_cycle():
    with tempfile.TemporaryDirectory() as tmpdir:
        workspace = Path(tmpdir)
        (workspace / "sample.py").write_text("def add(a, b):\n    return a + b\n")

        # 1. Register project
        proj_resp = client.post("/api/projects", json={
            "name": "E2E Test Workspace",
            "path": str(workspace),
        })
        assert proj_resp.status_code == 200
        proj = proj_resp.json()
        assert proj["name"] == "E2E Test Workspace"

        # 2. Check files
        files_resp = client.get(f"/api/projects/{proj['id']}/files")
        assert files_resp.status_code == 200
        file_list = files_resp.json()["tree"]
        assert any(f["name"] == "sample.py" for f in file_list)

        # 3. Create session with Supervised mode
        sess_resp = client.post("/api/sessions", json={
            "project_id": proj["id"],
            "title": "Autonomous Coding Session",
            "provider": "mock",
            "approval_mode": "Autonomous",
        })
        assert sess_resp.status_code == 200
        sess = sess_resp.json()

        # 4. Post prompt to run agent
        msg_resp = client.post(f"/api/sessions/{sess['id']}/messages", json={
            "content": "Analyze project and list files",
        })
        assert msg_resp.status_code == 200
        task_data = msg_resp.json()["task"]

        # Wait a moment for background agent loop to complete
        await asyncio.sleep(1.0)

        # 5. Check session state
        sess_detail = client.get(f"/api/sessions/{sess['id']}").json()
        assert len(sess_detail["messages"]) >= 2
        assert len(sess_detail["tasks"]) >= 1

        # 6. Check provider switching in session
        switch_resp = client.patch(f"/api/sessions/{sess['id']}", json={
            "provider": "local_qwen",
            "model": "qwen2.5-coder:latest",
        })
        assert switch_resp.status_code == 200
        assert switch_resp.json()["provider"] == "local_qwen"
        assert switch_resp.json()["model"] == "qwen2.5-coder:latest"
