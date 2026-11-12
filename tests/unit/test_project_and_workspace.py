import pytest
import tempfile
import asyncio
from pathlib import Path
from fastapi.testclient import TestClient
from backend.main import app
from backend.database.models import init_db, SessionLocal, Project
from backend.config.workspace_manager import workspace_manager

client = TestClient(app)

def test_project_deletion():
    init_db()
    with tempfile.TemporaryDirectory() as tmpdir:
        proj_dir = Path(tmpdir) / "test_delete_proj"
        proj_dir.mkdir()
        (proj_dir / "file.txt").write_text("hello")

        db = SessionLocal()
        proj = Project(name="ToDelete", path=str(proj_dir), project_type="local")
        db.add(proj)
        db.commit()
        db.refresh(proj)
        proj_id = proj.id
        db.close()

        # Delete without delete_files
        res = client.delete(f"/api/projects/{proj_id}?delete_files=false")
        assert res.status_code == 200
        assert res.json()["files_deleted"] is False
        assert proj_dir.exists()

        # Re-add to test with delete_files
        db = SessionLocal()
        proj2 = Project(name="ToDeleteFiles", path=str(proj_dir), project_type="local")
        db.add(proj2)
        db.commit()
        db.refresh(proj2)
        proj2_id = proj2.id
        db.close()

        res2 = client.delete(f"/api/projects/{proj2_id}?delete_files=true")
        assert res2.status_code == 200
        assert res2.json()["files_deleted"] is True
        assert not proj_dir.exists()

def test_create_empty_project():
    init_db()
    res = client.post("/api/projects", json={
        "name": "My New Empty Project",
        "creation_type": "empty",
    })
    assert res.status_code == 200
    data = res.json()
    assert data["name"] == "My New Empty Project"
    created_path = Path(data["path"])
    assert created_path.exists()
    assert (created_path / "README.md").exists()

@pytest.mark.asyncio
async def test_workspace_dir_migration_and_cancel():
    init_db()
    with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
        dir1 = Path(tmp1) / "ws1"
        dir2 = Path(tmp2) / "ws2"
        dir1.mkdir()

        # Create sample files
        (dir1 / "p1").mkdir()
        (dir1 / "p1" / "test.txt").write_text("content 1")
        (dir1 / "p2").mkdir()
        (dir1 / "p2" / "test2.txt").write_text("content 2")

        # Set workspace dir
        db = SessionLocal()
        workspace_manager.set_workspaces_dir(db, dir1)
        proj = Project(name="MigrateProj", path=str(dir1 / "p1"), project_type="local")
        db.add(proj)
        db.commit()
        proj_id = proj.id
        db.close()

        # Test migration
        await workspace_manager.migrate_workspaces(SessionLocal, dir1, dir2)
        status = workspace_manager.get_migration_status()
        assert status["status"] == "completed"
        assert (dir2 / "p1" / "test.txt").exists()
        assert (dir2 / "p1" / "test.txt").read_text() == "content 1"
        assert not (dir1 / "p1" / "test.txt").exists()

        # Check DB updated
        db2 = SessionLocal()
        updated_proj = db2.query(Project).filter(Project.id == proj_id).first()
        assert Path(updated_proj.path).resolve() == (dir2 / "p1").resolve()
        db2.close()

def test_project_sessions_lifecycle():
    init_db()
    # Create project
    res = client.post("/api/projects", json={
        "name": "SessionTestProj",
        "creation_type": "empty",
    })
    assert res.status_code == 200
    proj_data = res.json()
    proj_id = proj_data["id"]

    # List sessions initially
    res_list = client.get(f"/api/projects/{proj_id}/sessions")
    assert res_list.status_code == 200
    sessions = res_list.json()
    assert isinstance(sessions, list)

    # Create session for project
    res_create = client.post(f"/api/projects/{proj_id}/sessions", json={
        "title": "Feature Session",
        "approval_mode": "Autonomous",
    })
    assert res_create.status_code == 200
    sess_data = res_create.json()
    assert sess_data["title"] == "Feature Session"
    assert sess_data["project_id"] == proj_id
    sess_id = sess_data["id"]

    # Verify session is in list
    res_list2 = client.get(f"/api/projects/{proj_id}/sessions")
    assert res_list2.status_code == 200
    sessions2 = res_list2.json()
    assert any(s["id"] == sess_id for s in sessions2)

    # Delete session
    res_del = client.delete(f"/api/sessions/{sess_id}")
    assert res_del.status_code == 200
    assert res_del.json()["deleted_id"] == sess_id

    # Verify session is removed
    res_list3 = client.get(f"/api/projects/{proj_id}/sessions")
    assert res_list3.status_code == 200
    sessions3 = res_list3.json()
    assert not any(s["id"] == sess_id for s in sessions3)
