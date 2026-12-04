import pytest
import tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from backend.main import app
from backend.database.models import init_db

client = TestClient(app)

def setup_module():
    init_db()

def test_api_projects_and_sessions():
    with tempfile.TemporaryDirectory() as tmpdir:
        # 1. Create a local project
        resp = client.post("/api/projects", json={
            "name": "Integration Test Project",
            "path": tmpdir,
        })
        assert resp.status_code == 200
        proj_data = resp.json()
        proj_id = proj_data["id"]
        assert proj_data["name"] == "Integration Test Project"

        # 2. Get project details
        get_resp = client.get(f"/api/projects/{proj_id}")
        assert get_resp.status_code == 200
        assert get_resp.json()["project"]["id"] == proj_id

        # 3. Create a session
        sess_resp = client.post("/api/sessions", json={
            "project_id": proj_id,
            "title": "Test Session",
            "provider": "mock",
        })
        assert sess_resp.status_code == 200
        sess_data = sess_resp.json()
        sess_id = sess_data["id"]

        # 4. Post a message to trigger agent task
        msg_resp = client.post(f"/api/sessions/{sess_id}/messages", json={
            "content": "List files",
        })
        assert msg_resp.status_code == 200
        assert "task" in msg_resp.json()

        # 5. Check provider settings
        prov_resp = client.get("/api/settings/providers")
        assert prov_resp.status_code == 200
        assert any(p["provider_name"] == "mock" for p in prov_resp.json())


def test_agent_prompt_settings_endpoints():
    try:
        r = client.get("/api/settings/agent-prompt")
        assert r.status_code == 200
        assert "DPC" not in r.json()["defaults"]["rules"]

        r = client.put("/api/settings/agent-prompt", json={"rules": "1. Only edit what is asked."})
        assert r.status_code == 200
        body = r.json()
        assert body["sections"]["rules"] == "1. Only edit what is asked."
        assert body["customized"]["rules"] is True
        assert body["customized"]["system_prompt"] is False

        r = client.post("/api/settings/agent-prompt/reset", json={"sections": ["bogus"]})
        assert r.status_code == 400
    finally:
        r = client.post("/api/settings/agent-prompt/reset", json={})
        assert r.status_code == 200
        assert r.json()["customized"]["rules"] is False


def test_dpc_directory_can_be_opened_as_project():
    with tempfile.TemporaryDirectory() as tmpdir:
        dpc = Path(tmpdir) / "DPC"
        dpc.mkdir()
        resp = client.post("/api/projects", json={"name": "DPC project", "path": str(dpc)})
        assert resp.status_code == 200
