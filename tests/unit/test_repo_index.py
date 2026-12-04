import os
import time

import pytest
from fastapi.testclient import TestClient

from backend.context import repo_scanner
from backend.context.repo_index import INDEX_VERSION, RepoIndexStore
from backend.database.models import Project, RepoIndex


@pytest.fixture
def proj(isolated_db, tmp_path):
    ws = tmp_path / "repo"
    (ws / "app").mkdir(parents=True)
    for i in range(30):
        (ws / "app" / f"m{i}.py").write_text(f"def f{i}():\n    return {i}\n")
    (ws / "venv").mkdir(); (ws / "venv" / "pyvenv.cfg").write_text("x"); (ws / "venv" / "j.py").write_text("def j(): pass")
    db = isolated_db()
    p = Project(name="p", path=str(ws), project_type="local")
    db.add(p); db.commit()
    return type("P", (), dict(db=db, id=p.id, ws=ws, factory=isolated_db))


def count_parses(monkeypatch):
    calls = []
    orig = repo_scanner.RepoScanner.extract_symbols
    monkeypatch.setattr(repo_scanner.RepoScanner, "extract_symbols", staticmethod(lambda *a, **k: (calls.append(1), orig(*a, **k))[1]))
    repo_scanner._SYMBOL_CACHE.clear()      # the in-memory cache must not hide what the DB index saves
    return calls


def test_first_run_builds_and_persists_then_next_session_reads_nothing(proj, monkeypatch):
    calls = count_parses(monkeypatch)
    m1, info1 = RepoIndexStore.refresh_sync(proj.db, proj.id, proj.ws)
    assert info1["source"] == "built" and len(calls) == 30 and info1["added"] == 30
    assert proj.db.query(RepoIndex).count() == 1

    # simulate: server restart + brand new session -> fresh DB session, empty in-memory cache
    repo_scanner._SYMBOL_CACHE.clear(); calls.clear()
    db2 = proj.factory()
    m2, info2 = RepoIndexStore.refresh_sync(db2, proj.id, proj.ws)
    assert info2["source"] == "cached" and info2["reused"] == 30 and calls == []    # zero files re-read
    assert m2.render() == m1.render()
    assert "up to date" in info2["message"]


def test_only_changed_new_and_removed_files_are_touched(proj, monkeypatch):
    RepoIndexStore.refresh_sync(proj.db, proj.id, proj.ws)
    calls = count_parses(monkeypatch)

    f = proj.ws / "app" / "m3.py"
    f.write_text("def f3():\n    return 3\n\ndef brand_new_helper():\n    pass\n")
    os.utime(f, (time.time() + 5, time.time() + 5))
    (proj.ws / "app" / "added.py").write_text("class Added: pass\n")
    (proj.ws / "app" / "m7.py").unlink()

    m, info = RepoIndexStore.refresh_sync(proj.db, proj.id, proj.ws)
    assert info["source"] == "updated"
    assert (info["reparsed"], info["added"], info["removed"], info["reused"]) == (1, 1, 1, 28)
    assert len(calls) == 2                                              # only the changed + the new file were read
    by = {x.path: x for x in m.files}
    assert "brand_new_helper" in by["app/m3.py"].symbols and "Added" in by["app/added.py"].symbols and "app/m7.py" not in by

    # ...and the update itself is persisted
    m2, info2 = RepoIndexStore.refresh_sync(proj.factory(), proj.id, proj.ws)
    assert info2["source"] == "cached" and "brand_new_helper" in {x.path: x for x in m2.files}["app/m3.py"].symbols


def test_ignored_folders_never_enter_the_stored_index(proj):
    m, _ = RepoIndexStore.refresh_sync(proj.db, proj.id, proj.ws)
    row = proj.db.query(RepoIndex).first()
    assert not any(r[0].startswith("venv/") for r in row.data["files"]) and "venv" in row.data["ignored_dir_names"]


def test_index_is_discarded_when_path_version_or_data_is_wrong(proj, tmp_path):
    RepoIndexStore.refresh_sync(proj.db, proj.id, proj.ws)
    assert RepoIndexStore.load(proj.db, proj.id, proj.ws) is not None
    assert RepoIndexStore.load(proj.db, proj.id, tmp_path / "somewhere_else") is None      # project moved

    row = proj.db.query(RepoIndex).first()
    row.version = INDEX_VERSION + 1; proj.db.commit()
    assert RepoIndexStore.load(proj.db, proj.id, proj.ws) is None                          # old format
    _, info = RepoIndexStore.refresh_sync(proj.db, proj.id, proj.ws)
    assert info["source"] == "built"                                                       # silently rebuilt

    row = proj.db.query(RepoIndex).first()
    row.data = {"garbage": True}; proj.db.commit()
    assert RepoIndexStore.load(proj.db, proj.id, proj.ws) is None                          # damaged -> no crash
    assert RepoIndexStore.refresh_sync(proj.db, proj.id, proj.ws)[1]["source"] == "built"


def test_force_rebuild_and_summary_and_cascade_delete(proj):
    assert RepoIndexStore.summary(proj.db, proj.id) == {"indexed": False}
    RepoIndexStore.refresh_sync(proj.db, proj.id, proj.ws)
    s = RepoIndexStore.summary(proj.db, proj.id)
    assert s["indexed"] and s["files"] == 30 and s["languages"] == {"Python": 30}
    assert RepoIndexStore.refresh_sync(proj.db, proj.id, proj.ws, force=True)[1]["source"] == "built"
    assert proj.db.query(RepoIndex).count() == 1                                           # upsert, never duplicates

    proj.db.delete(proj.db.query(Project).filter(Project.id == proj.id).first()); proj.db.commit()
    assert proj.db.query(RepoIndex).count() == 0                                           # removed with the project


async def test_async_refresh_matches_sync(proj):
    m, info = await RepoIndexStore.refresh(proj.db, proj.id, proj.ws)
    assert info["source"] == "built" and len(m.files) == 30
    assert (await RepoIndexStore.refresh(proj.db, proj.id, proj.ws))[1]["source"] == "cached"


# ---- API: indexing starts on import; status + rebuild endpoints ---------------------------------
def test_import_triggers_background_index_and_endpoints_work(isolated_db, tmp_path, monkeypatch):
    from backend.api import routes
    from backend.database.models import get_db
    from backend.main import app

    ws = tmp_path / "imported"; ws.mkdir()
    for i in range(5):
        (ws / f"a{i}.py").write_text(f"def g{i}(): pass\n")

    monkeypatch.setattr(routes, "SessionLocal", isolated_db)
    def override():
        d = isolated_db()
        try: yield d
        finally: d.close()
    app.dependency_overrides[get_db] = override
    try:
        client = TestClient(app)
        r = client.post("/api/projects", json={"path": str(ws), "name": "imp", "creation_type": "import"})
        assert r.status_code == 200, r.text
        pid = r.json()["id"]

        idx = client.get(f"/api/projects/{pid}/index").json()          # built by the background task, before any session
        assert idx["indexed"] and idx["files"] == 5

        (ws / "late.py").write_text("def late(): pass\n")
        rb = client.post(f"/api/projects/{pid}/index/rebuild").json()
        assert rb["files"] == 6 and "Indexed" in rb["message"]
        assert client.get("/api/projects/nope/index").status_code == 404
    finally:
        app.dependency_overrides.pop(get_db, None)
