"""Export / import of every configurable part (sections) and documents dropped onto the chat."""
import base64
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.agent.documents import DocumentError, normalize_documents
from backend.api.schemas import DocumentIn
from backend.database.models import (
    Base, Message, Project, ProjectMemory, ProviderAccount, Session, SystemSetting, Task, get_db,
)
from backend.main import app
from backend.security.manager import security_manager


def make_pdf(text: str) -> bytes:
    """A tiny one-page PDF with `text` (hand-written, so no extra library is needed)."""
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 100] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        None,
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    stream = f"BT /F1 12 Tf 20 50 Td ({text}) Tj ET"
    objs[3] = f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream"
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


# ------------------------------------------------------------------------------------------------ documents
def test_txt_md_and_pdf_text_is_extracted():
    docs = normalize_documents([
        DocumentIn(name="a.txt", data=b64(b"plain text")),
        DocumentIn(name="b.md", data=b64(b"# Title\r\nbody")),
        DocumentIn(name="c.pdf", mime="application/pdf", data=b64(make_pdf("Hello PDF spec"))),
    ])
    assert [d["kind"] for d in docs] == ["txt", "md", "pdf"]
    assert docs[1]["text"] == "# Title\nbody"
    assert "Hello PDF spec" in docs[2]["text"] and docs[2]["pages"] == 1


def test_bad_documents_are_refused_with_a_clear_message():
    for bad, needle in [
        (DocumentIn(name="x.exe", data=b64(b"MZ")), "not a TXT, MD or PDF"),
        (DocumentIn(name="x.txt", data="@@@"), "base64"),
        (DocumentIn(name="x.txt", data=b64(b"")), "empty"),
        (DocumentIn(name="x.pdf", data=b64(b"not a pdf")), "PDF"),
    ]:
        with pytest.raises(DocumentError) as err:
            normalize_documents([bad])
        assert needle in str(err.value)


@pytest.fixture
def api(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'api.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    yield TestClient(app), factory
    app.dependency_overrides.pop(get_db, None)
    engine.dispose()


def test_message_with_a_dropped_document_stores_the_text_but_does_not_send_it_back(api, monkeypatch):
    from backend.api import routes
    monkeypatch.setattr(routes.agent_manager, "start_task", lambda task_id: None)
    client, factory = api
    db = factory()
    proj = Project(name="P", path="/tmp/p", project_type="local"); db.add(proj); db.commit()
    sess = Session(project_id=proj.id, mode="advanced"); db.add(sess); db.commit()
    sid = sess.id
    db.close()
    r = client.post(f"/api/sessions/{sid}/messages", json={
        "content": "", "documents": [{"name": "spec.md", "data": b64(b"# Spec\nThe widget has 3 buttons.")}]})
    assert r.status_code == 200, r.text
    assert r.json()["message"]["documents"] == [{"name": "spec.md", "kind": "md", "chars": 32, "truncated": False}]   # no text
    db = factory()
    assert "3 buttons" in db.query(Message).one().documents[0]["text"]
    db.close()
    got = client.get(f"/api/sessions/{sid}").json()
    assert "text" not in got["messages"][0]["documents"][0]
    bad = client.post(f"/api/sessions/{sid}/messages", json={"content": "x", "documents": [{"name": "a.exe", "data": b64(b"MZ")}]})
    assert bad.status_code == 400


def test_session_mode_accepts_advanced_and_the_old_name(api):
    client, factory = api
    db = factory(); proj = Project(name="P", path="/tmp/p", project_type="local"); db.add(proj); db.commit(); pid = proj.id; db.close()
    a = client.post("/api/sessions", json={"project_id": pid, "mode": "advanced"}).json()
    b = client.post("/api/sessions", json={"project_id": pid, "mode": "reverse_engineering"}).json()
    assert a["mode"] == "advanced" and b["mode"] == "advanced" and a["unlimited_steps"] is True
    assert client.post("/api/sessions", json={"project_id": pid, "mode": "nope"}).status_code == 400


# ------------------------------------------------------------------------------------------------ bundle sections
def seed(factory, tmp_path):
    db = factory()
    ghidra_root = tmp_path / "ghidra_cache_root"
    for k, v in [("agent_prompt_intro", "be brief"), ("default_step_limit", "40"), ("ghidra_enabled", "true"),
                 ("ghidra_max_heap_mb", "4096"), ("ghidra_projects_dir", str(ghidra_root)), ("rea_command", "npx"),
                 ("local_ai_provider", "ollama"), ("local_ai_model", "qwen2.5-coder:7b")]:
        db.add(SystemSetting(key=k, value=v))
    db.add(ProviderAccount(provider_name="openai", label="Hosted", encrypted_api_key=security_manager.encrypt_secret("sk-secret-1"),
                           rate_limit_delay_seconds=3.0, rate_limit_delay_manual=True))
    db.add(ProviderAccount(provider_name="ollama", label="Local", base_url="http://localhost:11434/v1", default_model="qwen2.5-coder:7b"))
    work = tmp_path / "work"; work.mkdir(); (work / "main.py").write_text("print(1)")
    proj = Project(name="Proj", path=str(work), project_type="local"); db.add(proj); db.commit()
    db.add(ProjectMemory(project_id=proj.id, key="k", content="remember", category="general"))
    s = Session(project_id=proj.id, title="Chat 1", provider="openai", model="gpt-4o", mode="advanced", re_state={"digest": "d"}); db.add(s); db.commit()
    db.add(Message(session_id=s.id, role="user", content="hello", documents=[{"name": "spec.md", "kind": "md", "text": "SPEC TEXT"}]))
    db.add(Task(session_id=s.id, prompt="do it", status="Completed")); db.commit()
    gdir = ghidra_root / proj.id; gdir.mkdir(parents=True)
    (gdir / "prog.gpr").write_text("ghidra db"); (gdir / "prog.lock").write_text("lock")
    pid = proj.id
    db.close()
    return pid


def zip_names(resp):
    return zipfile.ZipFile(io.BytesIO(resp.content))


def test_export_sections_are_independent(api, tmp_path):
    client, factory = api
    seed(factory, tmp_path)
    r = client.post("/api/settings/bundle/export", json={"sections": ["ghidra_config", "rea_config"]})
    z = zip_names(r)
    man = json.loads(z.read("manifest.json"))
    names = z.namelist()
    assert "accounts.json" not in names and not any(n.startswith("projects/") for n in names)
    rows = json.loads(z.read("settings.json"))["system_settings"]
    assert {x["key"] for x in rows} == {"ghidra_enabled", "ghidra_max_heap_mb", "ghidra_projects_dir", "rea_command"}
    assert man["sections"]["ghidra_config"]["included"] and not man["sections"]["settings"]["included"]

    r = client.post("/api/settings/bundle/export", json={"sections": ["chats"]})
    z = zip_names(r)
    payload = json.loads(z.read("projects/001/project.json"))
    sess = payload["sessions"][0]
    assert sess["messages"][0]["documents"][0]["text"] == "SPEC TEXT" and "provider" not in sess and "tasks" not in sess
    assert payload["memories"] == []

    r = client.post("/api/settings/bundle/export", json={"sections": ["sessions"]})
    sess = json.loads(zip_names(r).read("projects/001/project.json"))["sessions"][0]
    assert sess["messages"] == [] and sess["mode"] == "advanced" and sess["re_state"] == {"digest": "d"} and len(sess["tasks"]) == 1

    assert client.post("/api/settings/bundle/export", json={"sections": []}).status_code == 400
    assert client.post("/api/settings/bundle/export", json={"sections": ["bogus"]}).status_code == 400


def test_keys_need_a_passphrase_and_local_ai_accounts_travel_with_local_ai_setup(api, tmp_path):
    client, factory = api
    seed(factory, tmp_path)
    assert client.post("/api/settings/bundle/export", json={"sections": ["api_keys"]}).status_code == 400
    z = zip_names(client.post("/api/settings/bundle/export", json={"sections": ["api_keys"], "passphrase": "correct horse"}))
    accts = json.loads(z.read("accounts.json"))["accounts"]
    assert [a["label"] for a in accts] == ["Hosted"] and b"sk-secret-1" not in z.read("accounts.json")
    # local runtime accounts have no key: no passphrase needed, and they come with the local_ai_setup section
    z = zip_names(client.post("/api/settings/bundle/export", json={"sections": ["local_ai_setup"]}))
    assert [a["label"] for a in json.loads(z.read("accounts.json"))["accounts"]] == ["Local"]
    rows = json.loads(z.read("settings.json"))["system_settings"]
    assert {x["key"] for x in rows} == {"local_ai_provider", "local_ai_model"}


def test_full_round_trip_into_a_fresh_installation(api, tmp_path):
    client, factory = api
    pid = seed(factory, tmp_path)
    r = client.post("/api/settings/bundle/export", json={
        "sections": ["settings", "ghidra_config", "rea_config", "local_ai_setup", "api_keys", "projects", "chats", "sessions", "ghidra_cache"],
        "passphrase": "correct horse", "include_files": True})
    assert r.status_code == 200
    data = r.content
    z = zipfile.ZipFile(io.BytesIO(data))
    assert "projects/001/ghidra/prog.gpr" in z.namelist() and "projects/001/ghidra/prog.lock" not in z.namelist()   # lock files are left out
    assert "projects/001/files/main.py" in z.namelist()

    # a second, empty installation
    engine2 = create_engine(f"sqlite:///{tmp_path / 'second.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine2)
    f2 = sessionmaker(autocommit=False, autoflush=False, bind=engine2)

    def override2():
        db = f2()
        try:
            yield db
        finally:
            db.close()
    app.dependency_overrides[get_db] = override2

    insp = client.post("/api/settings/bundle/inspect", files={"file": ("b.zip", data)}, data={"passphrase": "correct horse"}).json()
    assert insp["passphrase_ok"] is True and insp["sections"]["ghidra_cache"]["included"] and insp["sections"]["chats"]["included"]

    # only chats + the Ghidra settings first: nothing else may appear
    ghidra_root = tmp_path / "new_ghidra"
    f = f2(); f.add(SystemSetting(key="ghidra_projects_dir", value=str(ghidra_root))); f.commit(); f.close()
    res = client.post("/api/settings/bundle/import", files={"file": ("b.zip", data)}, data={
        "sections": "chats,ghidra_config", "project_paths": json.dumps({"1": str(tmp_path / "restored")})})
    assert res.status_code == 200, res.text
    db = f2()
    assert db.query(ProviderAccount).count() == 0 and db.query(Task).count() == 0 and db.query(ProjectMemory).count() == 0
    assert db.query(Message).one().documents[0]["text"] == "SPEC TEXT"
    keys = {s.key: s.value for s in db.query(SystemSetting)}
    assert keys["ghidra_max_heap_mb"] == "4096" and keys["ghidra_projects_dir"] == str(ghidra_root)   # machine folder kept as on this machine
    assert "agent_prompt_intro" not in keys
    db.close()

    # then everything (the project is already there -> skipped; accounts and the rest arrive)
    res = client.post("/api/settings/bundle/import", files={"file": ("b.zip", data)}, data={"passphrase": "correct horse", "sections": ",".join(
        ["settings", "local_ai_setup", "api_keys", "sessions", "projects", "ghidra_cache"])})
    assert res.status_code == 200, res.text
    db = f2()
    labels = {a.label: a for a in db.query(ProviderAccount)}
    assert set(labels) == {"Hosted", "Local"}
    assert security_manager.decrypt_secret(labels["Hosted"].encrypted_api_key) == "sk-secret-1"
    assert labels["Hosted"].rate_limit_delay_manual is True and labels["Hosted"].rate_limit_delay_seconds == 3.0
    assert {s.key for s in db.query(SystemSetting)} >= {"agent_prompt_intro", "default_step_limit", "local_ai_model"}
    db.close()
    wrong = client.post("/api/settings/bundle/import", files={"file": ("b.zip", data)}, data={"passphrase": "nope nope", "sections": "api_keys"})
    assert wrong.status_code == 400
    assert pid  # silence linter


def test_ghidra_cache_is_restored_for_a_new_project(api, tmp_path):
    client, factory = api
    seed(factory, tmp_path)
    data = client.post("/api/settings/bundle/export", json={"sections": ["projects", "ghidra_cache"], "include_files": True}).content
    # import into the SAME database (new project id) with another cache folder
    new_cache = tmp_path / "other_cache"
    db = factory(); db.query(SystemSetting).filter(SystemSetting.key == "ghidra_projects_dir").first().value = str(new_cache); db.commit(); db.close()
    res = client.post("/api/settings/bundle/import", files={"file": ("b.zip", data)}, data={
        "sections": "ghidra_cache,projects", "project_paths": json.dumps({"1": str(tmp_path / "work2")})}).json()
    proj = [p for p in res["projects"] if p["status"] == "imported"][0]
    assert proj["ghidra_files_restored"] == 1
    assert (new_cache / proj["id"] / "prog.gpr").read_text() == "ghidra db"


def test_old_version_1_bundles_still_import(api, tmp_path):
    client, factory = api
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", json.dumps({"format": "relay-bundle", "version": 1, "keys": {"included": False},
                                                "settings": {"included": True, "count": 2}, "projects": []}))
        z.writestr("settings.json", json.dumps({"system_settings": [{"key": "ghidra_max_heap_mb", "value": "999"}, {"key": "default_step_limit", "value": "7"}]}))
    res = client.post("/api/settings/bundle/import", files={"file": ("old.zip", buf.getvalue())}, data={"sections": "ghidra_config"})
    assert res.status_code == 200
    db = factory()
    assert {s.key for s in db.query(SystemSetting)} == {"ghidra_max_heap_mb"}
    db.close()
