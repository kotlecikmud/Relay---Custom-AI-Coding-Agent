"""Update system tests. Everything runs offline against a local bare git repository that plays the role of GitHub
(a `release` branch built exactly like the CI workflow builds it); the GitHub API calls are replaced by reads of
that repository. Standard library only, so they also run without the backend's dependencies:

    python -m pytest tests/updater --noconftest
"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, REPO.as_posix())

from backend.updater import applier as applier_mod  # noqa: E402
from backend.updater import archive as ar  # noqa: E402
from backend.updater import backup as backup_mod  # noqa: E402
from backend.updater import changelog as cl  # noqa: E402
from backend.updater import config as config_mod  # noqa: E402
from backend.updater import github, service, whatsnew  # noqa: E402
from backend.updater import manifest as mf  # noqa: E402
from backend.updater import version as ver  # noqa: E402
from backend.updater.errors import UpdateError  # noqa: E402
from backend.updater.gitops import Git  # noqa: E402
from backend.updater.state import UpdateState  # noqa: E402


# ----------------------------------------------------------------------------------------- helpers
def git(cwd, *args, check=True):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    p = subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise AssertionError(f"git {args} failed: {p.stderr}")
    return p.stdout.strip()


def changelog_json(*versions):
    entries = [{"version": v, "date": "2026-01-01", "changes": [{"type": "added", "en": f"feature {v}", "pl": f"funkcja {v}"}]}
               for v in versions]
    return json.dumps({"schema": 1, "unreleased": [], "entries": entries})


def release_files(version, extra=None, versions=None):
    files = {
        "VERSION": version + "\n",
        "CHANGELOG.json": changelog_json(*(versions or [version])),
        "requirements.txt": "pydantic\n",
        "backend/__init__.py": "",
        "backend/app.txt": f"app {version}\n",
        ".gitattributes": "* -text\n",
    }
    files.update(extra or {})
    return files


def publish(origin: Path, work: Path, files: dict, tamper=None, symlink=False):
    """What the CI workflow does: replace the whole tree of the release branch, add the manifest, commit, push."""
    if not origin.exists():
        git(origin.parent, "init", "-q", "--bare", origin.name)
        git(origin, "symbolic-ref", "HEAD", "refs/heads/release")
    if work.exists():
        for p in work.iterdir():
            if p.name != ".git":
                subprocess.run(["rm", "-rf", str(p)])
    else:
        git(work.parent, "init", "-q", work.name)
        git(work, "remote", "add", "origin", str(origin))
        git(work, "checkout", "-q", "-B", "release")
        fetched = git(work, "fetch", "-q", "origin", "release", check=False)
        if git(work, "ls-remote", "--heads", "origin", "release"):
            git(work, "reset", "-q", "--hard", "FETCH_HEAD")
    data = {k: v.encode() for k, v in files.items()}
    manifest = mf.build_manifest(data, files["VERSION"].strip(), "d" * 40, "2026-01-01T00:00:00Z")
    if tamper:
        manifest = tamper(manifest)
    for path, content in data.items():
        dest = work / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
    (work / mf.MANIFEST_NAME).write_text(json.dumps(manifest, indent=2))
    if symlink:
        os.symlink("/etc/passwd", work / "evil")
    git(work, "add", "-A")
    git(work, "commit", "-q", "--allow-empty", "-m", "release " + files["VERSION"].strip())
    git(work, "push", "-q", "-f", "origin", "release")
    return git(origin, "rev-parse", "refs/heads/release")


@pytest.fixture
def env(tmp_path, monkeypatch):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    sha1 = publish(origin, work, release_files("1.0.0"))
    user = tmp_path / "user"
    git(tmp_path, "clone", "-q", "--branch", "release", str(origin), str(user))
    git(user, "config", "user.email", "u@u")
    git(user, "config", "user.name", "u")
    (user / ".env").write_text("SECRET_KEY=original-secret\n")
    (user / "data" / "database").mkdir(parents=True)
    db = user / "data" / "database" / "agent.db"
    con = sqlite3.connect(db)
    con.execute("create table system_settings(key text, value text)")
    con.execute("insert into system_settings values('lang','pl')")
    con.commit()
    con.close()
    (user / "data" / "note.json").write_text('{"keep": true}')

    environ = {"RELAY_UPDATE_GIT_URL": str(origin), "RELAY_UPDATE_REPO": "o/r", "RELAY_UPDATE_BRANCH": "release"}
    cfg = config_mod.load_config(user, environ={**environ, "DATABASE_URL": "sqlite:///./data/database/agent.db"})

    def fake_head(_cfg):
        return {"sha": git(origin, "rev-parse", "refs/heads/release"), "signature_verified": False}

    def fake_raw(_cfg, sha, path):
        return subprocess.run(["git", "show", f"{sha}:{path}"], cwd=str(origin), capture_output=True, check=True).stdout

    monkeypatch.setattr(github, "get_branch_head", fake_head)
    monkeypatch.setattr(github, "get_raw", fake_raw)

    class E:
        pass

    e = E()
    e.origin, e.work, e.user, e.cfg, e.sha1, e.db = origin, work, user, cfg, sha1, db
    e.publish = lambda files, **kw: publish(origin, work, files, **kw)
    e.log = []
    return e


def db_value(db):
    con = sqlite3.connect(db)
    try:
        return con.execute("select value from system_settings where key='lang'").fetchone()[0]
    finally:
        con.close()


# ----------------------------------------------------------------------------------------- versions / changelog
def test_semver_ordering_and_bump():
    assert ver.is_newer("1.10.0", "1.9.9")
    assert ver.is_newer("1.0.0", "1.0.0-beta.2")
    assert ver.is_newer("1.0.0-beta.10", "1.0.0-beta.2")
    assert not ver.is_newer("1.0.0", "1.0.0")
    assert ver.bump("1.4.9", "patch") == "1.4.10" and ver.bump("1.4.9", "minor") == "1.5.0" and ver.bump("1.4.9", "major") == "2.0.0"
    with pytest.raises(UpdateError):
        ver.parse("v1.2")


def test_repository_files_are_consistent():
    """The real VERSION / CHANGELOG.json shipped in this repository are valid and agree."""
    current = ver.read_version(REPO)
    data = cl.load(REPO)
    assert cl.validate(data, current) == []
    assert (REPO / "CHANGELOG.md").read_text(encoding="utf-8") == cl.render_markdown(data)
    for e in data["entries"]:
        assert all(c.get("pl") for c in e["changes"]), f"Polish text missing in {e['version']}"


def test_changelog_range_and_validation():
    data = json.loads(changelog_json("1.3.0", "1.2.0", "1.1.0", "1.0.0"))
    assert [e["version"] for e in cl.entries_between(data, "1.1.0", "1.3.0")] == ["1.3.0", "1.2.0"]
    assert [e["version"] for e in cl.entries_between(data, None, "1.2.0")] == ["1.2.0"]
    assert cl.validate(data, "1.3.0") == []
    assert cl.validate(data, "9.9.9")  # no entry for the declared version
    bad = json.loads(changelog_json("1.0.0", "1.1.0"))
    assert any("newest first" in p for p in cl.validate(bad))


# ----------------------------------------------------------------------------------------- check
def test_check_reports_new_release_with_notes(env):
    assert service.check(env.cfg, force=True)["update_available"] is False
    env.publish(release_files("1.1.0", versions=["1.1.0", "1.0.0"]))
    res = service.check(env.cfg, force=True)
    assert res["ok"] and res["update_available"] and res["latest"] == "1.1.0"
    assert [n["version"] for n in res["notes"]] == ["1.1.0"]
    assert UpdateState(env.cfg).read_check()["latest"] == "1.1.0"


def test_check_offline_is_reported_not_raised(env, monkeypatch):
    def boom(_cfg):
        raise UpdateError("offline", "no network")
    monkeypatch.setattr(github, "get_branch_head", boom)
    res = service.check(env.cfg, force=True)
    assert res["ok"] is False and res["error"]["code"] == "offline"


def test_dev_checkout_never_updates(env):
    git(env.user, "switch", "-q", "-c", "dev")
    assert service.channel_state(env.cfg) == {"enabled": False, "reason": "dev_checkout", "branch": "dev", "mode": "none"}
    with pytest.raises(UpdateError) as ei:
        service.request_update(env.cfg)
    assert ei.value.code == "dev_checkout"


# ----------------------------------------------------------------------------------------- verification
def test_request_update_verifies_and_queues(env):
    new = env.publish(release_files("1.1.0", versions=["1.1.0", "1.0.0"]))
    pending = service.request_update(env.cfg, expected_sha=new)
    assert pending["sha"] == new and pending["version"] == "1.1.0" and pending["from_version"] == "1.0.0"
    assert UpdateState(env.cfg).read_pending()["sha"] == new
    assert Git(env.user).rev("refs/relay/update") == new
    assert (env.user / "VERSION").read_text().strip() == "1.0.0"     # nothing applied yet


def test_altered_file_is_rejected(env):
    def tamper(m):
        m["files"]["backend/app.txt"] = "0" * 64
        m["files_digest"] = mf.files_digest(m["files"])
        return m
    env.publish(release_files("1.1.0", versions=["1.1.0", "1.0.0"]), tamper=tamper)
    with pytest.raises(UpdateError) as ei:
        service.request_update(env.cfg)
    assert ei.value.code == "hash_mismatch" and "backend/app.txt" in ei.value.extra["changed"]
    assert UpdateState(env.cfg).read_pending() is None


def test_unlisted_extra_file_is_rejected(env):
    def tamper(m):
        m["files"].pop("backend/app.txt")
        m["files_digest"] = mf.files_digest(m["files"])
        return m
    env.publish(release_files("1.1.0", versions=["1.1.0", "1.0.0"]), tamper=tamper)
    with pytest.raises(UpdateError) as ei:
        service.request_update(env.cfg)
    assert ei.value.code == "hash_mismatch" and ei.value.extra["extra"] == ["backend/app.txt"]


def test_symlink_in_release_is_rejected(env):
    env.publish(release_files("1.1.0", versions=["1.1.0", "1.0.0"]), symlink=True)
    with pytest.raises(UpdateError) as ei:
        service.request_update(env.cfg)
    assert ei.value.code == "unsafe_tree"


def test_api_sha_mismatch_is_rejected(env, monkeypatch):
    env.publish(release_files("1.1.0", versions=["1.1.0", "1.0.0"]))
    monkeypatch.setattr(github, "get_branch_head", lambda _c: {"sha": "a" * 40, "signature_verified": False})
    with pytest.raises(UpdateError) as ei:
        service.request_update(env.cfg)
    assert ei.value.code == "sha_mismatch"
    assert Git(env.user).rev("refs/relay/update") is None          # the unverified fetch was discarded


def test_release_moved_since_check(env):
    env.publish(release_files("1.1.0", versions=["1.1.0", "1.0.0"]))
    with pytest.raises(UpdateError) as ei:
        service.request_update(env.cfg, expected_sha="b" * 40)
    assert ei.value.code == "release_changed"


def test_downgrade_and_same_version_rejected(env):
    env.publish(release_files("1.0.0", extra={"backend/app.txt": "different\n"}))
    with pytest.raises(UpdateError) as ei:
        service.request_update(env.cfg)
    assert ei.value.code == "not_newer"


def test_generated_lock_file_never_blocks_update(env):
    """npm rewrites frontend/package-lock.json on every machine; that must not stop an update (regression)."""
    env.publish(release_files("1.0.0", extra={"frontend/package-lock.json": '{"v": 1}\n', "backend/app.txt": "x\n"}))
    # make the user's checkout contain the lock file, then let "npm" modify it
    git(env.user, "pull", "-q", "--ff-only", "origin", "release")
    new = env.publish(release_files("1.1.0", extra={"frontend/package-lock.json": '{"v": 2}\n'}, versions=["1.1.0", "1.0.0"]))
    (env.user / "frontend" / "package-lock.json").write_text('{"v": "rewritten by npm"}\n')
    assert Git(env.user).modified_tracked_files() == []
    pending = service.request_update(env.cfg, new)
    applier_mod.Applier(env.cfg, env.log.append).begin(pending)
    assert (env.user / "frontend" / "package-lock.json").read_text() == '{"v": 2}\n'


def test_modified_file_names_are_reported_intact(env):
    (env.user / "backend" / "app.txt").write_text("edit\n")          # status line starts with a space: " M backend/app.txt"
    assert Git(env.user).modified_tracked_files() == ["backend/app.txt"]


def test_local_modification_blocks_update(env):
    env.publish(release_files("1.1.0", versions=["1.1.0", "1.0.0"]))
    (env.user / "backend" / "app.txt").write_text("my edit\n")
    with pytest.raises(UpdateError) as ei:
        service.request_update(env.cfg)
    assert ei.value.code == "local_changes"


# ----------------------------------------------------------------------------------------- apply / backup / rollback
def test_apply_success_backs_up_and_shows_whats_new(env):
    new = env.publish(release_files("1.1.0", extra={"backend/app.txt": "app 1.1.0 new\n"}, versions=["1.1.0", "1.0.0"]))
    pending = service.request_update(env.cfg, new)
    ap = applier_mod.Applier(env.cfg, env.log.append)
    ctx = ap.begin(pending)

    assert (env.user / "backend" / "app.txt").read_text() == "app 1.1.0 new\n"
    assert ver.read_version(env.user) == "1.1.0"
    assert Git(env.user).head() == new and Git(env.user).branch() == "release"
    # backup holds the configuration as it was BEFORE the update
    bdir = ctx.backup_dir
    assert (bdir / "files" / ".env").read_text() == "SECRET_KEY=original-secret\n"
    assert db_value(bdir / backup_mod.DB_COPY) == "pl"
    assert (bdir / "files" / "data" / "note.json").is_file()

    ap.finish(ctx)
    res = UpdateState(env.cfg).read_result()
    assert res["status"] == "success" and res["to_version"] == "1.1.0"
    assert UpdateState(env.cfg).read_pending() is None

    wn = whatsnew.whats_new(env.cfg)                       # first run: acknowledged version unknown -> current entry
    assert wn["show"] and wn["to_version"] == "1.1.0" and wn["entries"][0]["version"] == "1.1.0"
    UpdateState(env.cfg).write_seen_version("1.0.0")
    wn = whatsnew.whats_new(env.cfg)
    assert [e["version"] for e in wn["entries"]] == ["1.1.0"] and wn["from_version"] == "1.0.0"
    whatsnew.acknowledge(env.cfg)
    assert whatsnew.whats_new(env.cfg)["show"] is False
    assert UpdateState(env.cfg).read_result() is None      # success banner cleared with the acknowledgement


def test_failed_step_rolls_back_code_and_configuration(env, monkeypatch):
    new = env.publish(release_files("1.1.0", extra={"requirements.txt": "pydantic\nsomething-new\n"}, versions=["1.1.0", "1.0.0"]))
    pending = service.request_update(env.cfg, new)

    calls = []

    def fake_run(cmd, cwd, log, timeout=0):
        calls.append(cmd)
        if len(calls) > 1:      # the rollback re-installs the old requirements: that call succeeds
            return
        # simulate: pip fails half-way AND the new code had already scribbled over the configuration
        (env.user / ".env").write_text("SECRET_KEY=CORRUPTED\n")
        con = sqlite3.connect(env.db)
        con.execute("update system_settings set value='broken'")
        con.commit()
        con.close()
        raise UpdateError("step_failed", "pip exploded")

    monkeypatch.setattr(applier_mod, "_run", fake_run)
    ap = applier_mod.Applier(env.cfg, env.log.append)
    with pytest.raises(UpdateError) as ei:
        ap.begin(pending)
    assert ei.value.code == "step_failed" and ei.value.extra["rolled_back"] is True

    assert ver.read_version(env.user) == "1.0.0"
    assert Git(env.user).head() == env.sha1
    assert (env.user / ".env").read_text() == "SECRET_KEY=original-secret\n"
    assert db_value(env.db) == "pl"
    assert UpdateState(env.cfg).read_pending() is None
    assert len(calls) == 2      # failed install + reinstall of the previous requirements


def test_manual_rollback_after_unhealthy_start(env):
    new = env.publish(release_files("1.1.0", versions=["1.1.0", "1.0.0"]))
    ap = applier_mod.Applier(env.cfg, env.log.append)
    ctx = ap.begin(service.request_update(env.cfg, new))
    (env.user / ".env").write_text("SECRET_KEY=changed-by-new-version\n")
    ap.rollback(ctx, "new version did not start")
    assert ver.read_version(env.user) == "1.0.0" and Git(env.user).head() == env.sha1
    assert (env.user / ".env").read_text() == "SECRET_KEY=original-secret\n"


def test_only_recent_backups_are_kept(env):
    env.cfg.keep_backups = 2
    for i in range(4):
        d = env.cfg.backups_dir / f"update-2026010{i}-000000-v1.0.{i}"
        d.mkdir(parents=True)
        (d / "backup.json").write_text("{}")
    removed = backup_mod.prune_backups(env.cfg)
    assert len(removed) == 2 and len(backup_mod.list_backups(env.cfg)) == 2


# ----------------------------------------------------------------------------------------- supervisor end-to-end
FAKE_MAIN = '''
import http.server, json, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
VERSION = (ROOT / "VERSION").read_text().strip()
if (ROOT / "backend" / "CRASH").exists():
    sys.exit(3)
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path == "/api/health":
            body = json.dumps({"status": "ok", "version": VERSION}).encode()
        else:
            body = b"bye"
            self.server.stop = True
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
srv = http.server.HTTPServer(("127.0.0.1", int(os.environ["APP_PORT"])), H)
srv.stop = False
while not srv.stop:
    srv.handle_request()
sys.exit(0)
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def supervisor_files(version, extra=None, versions=None):
    files = release_files(version, versions=versions)
    files["backend/main.py"] = FAKE_MAIN
    files["scripts/run_server.py"] = (REPO / "scripts" / "run_server.py").read_text(encoding="utf-8")
    for p in (REPO / "backend" / "updater").glob("*.py"):
        files[f"backend/updater/{p.name}"] = p.read_text(encoding="utf-8")
    files.update(extra or {})
    return files


def run_supervisor(user, port, timeout=60):
    env = dict(os.environ, APP_PORT=str(port), RELAY_HEALTH_TIMEOUT="6", RELAY_UPDATE_BRANCH="release",
               RELAY_UPDATE_GIT_URL="unused", RELAY_UPDATE_REPO="o/r")
    return subprocess.Popen([sys.executable, "scripts/run_server.py"], cwd=str(user), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)


def collect(proc):
    """Output of the supervisor; if it does not end by itself, kill its whole process group (no orphan servers)."""
    try:
        out, _ = proc.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, 9)
        out, _ = proc.communicate()
        pytest.fail("supervisor did not exit:\n" + out)
    return out


def shutdown_when_up(port, expected_version, ready=lambda: True, timeout=40):
    """Wait until the supervisor has finished its own bookkeeping (`ready`) and the server reports the version, then stop it."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not ready():
            time.sleep(0.2)
            continue
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as r:
                if json.loads(r.read())["version"] == expected_version:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/shutdown", timeout=2).read()
                    return True
        except Exception:
            time.sleep(0.3)
    return False


@pytest.fixture
def sup_env(tmp_path, monkeypatch):
    origin, work, user = tmp_path / "origin.git", tmp_path / "work", tmp_path / "user"
    publish(origin, work, supervisor_files("1.0.0"))
    git(tmp_path, "clone", "-q", "--branch", "release", str(origin), str(user))
    (user / ".env").write_text("SECRET_KEY=original-secret\n")
    (user / "data" / "database").mkdir(parents=True)
    con = sqlite3.connect(user / "data" / "database" / "agent.db")
    con.execute("create table system_settings(key text, value text)")
    con.execute("insert into system_settings values('lang','pl')")
    con.commit()
    con.close()
    cfg = config_mod.load_config(user, environ={"RELAY_UPDATE_GIT_URL": str(origin), "RELAY_UPDATE_REPO": "o/r"})
    monkeypatch.setattr(github, "get_branch_head", lambda _c: {"sha": git(origin, "rev-parse", "refs/heads/release"), "signature_verified": False})
    monkeypatch.setattr(github, "get_raw", lambda _c, sha, path: subprocess.run(["git", "show", f"{sha}:{path}"], cwd=str(origin), capture_output=True, check=True).stdout)

    class S:
        pass
    s = S()
    s.origin, s.work, s.user, s.cfg = origin, work, user, cfg
    return s


def test_supervisor_applies_update_and_starts_new_version(sup_env):
    s = sup_env
    new = publish(s.origin, s.work, supervisor_files("1.1.0", versions=["1.1.0", "1.0.0"]))
    service.request_update(s.cfg, new)                 # what the server does when the user clicks "Update"
    port = free_port()
    proc = run_supervisor(s.user, port)
    ok = shutdown_when_up(port, "1.1.0", ready=lambda: (UpdateState(s.cfg).read_result() or {}).get("status") == "success")
    if not ok:
        os.killpg(proc.pid, 9)
    out = collect(proc)
    assert ok, out
    assert proc.returncode == 0, out
    assert "Update to 1.1.0 complete" in out
    assert ver.read_version(s.user) == "1.1.0"
    assert UpdateState(s.cfg).read_result()["status"] == "success"


def test_supervisor_rolls_back_a_version_that_does_not_start(sup_env):
    s = sup_env
    new = publish(s.origin, s.work, supervisor_files("1.1.0", extra={"backend/CRASH": "x"}, versions=["1.1.0", "1.0.0"]))
    service.request_update(s.cfg, new)
    port = free_port()
    proc = run_supervisor(s.user, port)
    ok = shutdown_when_up(port, "1.0.0", ready=lambda: (UpdateState(s.cfg).read_result() or {}).get("status") == "rolled_back")
    if not ok:
        os.killpg(proc.pid, 9)
    out = collect(proc)
    assert ok, out
    assert "Health check failed" in out and "ROLLBACK" in out
    assert ver.read_version(s.user) == "1.0.0"
    assert not (s.user / "backend" / "CRASH").exists()
    assert (s.user / ".env").read_text() == "SECRET_KEY=original-secret\n"
    res = UpdateState(s.cfg).read_result()
    assert res["status"] == "rolled_back" and res["to_version"] == "1.1.0" and res["error"]["code"] == "unhealthy"
    assert UpdateState(s.cfg).read_pending() is None


# ----------------------------------------------------------------------------------------- git-free channel (ZIP install)
import zipfile  # noqa: E402


def git_zip(origin: Path, sha: str, dest: Path, prefix: str = "") -> None:
    """What GitHub's archive service returns for a commit: a ZIP of the tree inside one top folder."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "archive", "--format=zip", f"--prefix={prefix or 'o-r-' + sha[:7] + '/'}", "-o", str(dest), sha],
                   cwd=str(origin), check=True)


@pytest.fixture
def zenv(tmp_path, monkeypatch):
    """An installation that was unpacked from the release ZIP: NO .git folder, the manifest sits in the root."""
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    sha1 = publish(origin, work, release_files("1.0.0", extra={"backend/old.txt": "going away\n", "frontend/package-lock.json": "{}\n"}))
    user = tmp_path / "user"
    first = tmp_path / "first.zip"
    git_zip(origin, sha1, first)
    with zipfile.ZipFile(first) as z:
        z.extractall(tmp_path / "unz")
    (tmp_path / "unz" / ("o-r-" + sha1[:7])).rename(user)
    (user / ".env").write_text("SECRET_KEY=original-secret\n")
    (user / "data" / "database").mkdir(parents=True)
    db = user / "data" / "database" / "agent.db"
    con = sqlite3.connect(db)
    con.execute("create table system_settings(key text, value text)")
    con.execute("insert into system_settings values('lang','pl')")
    con.commit()
    con.close()
    (user / "data" / "note.json").write_text('{"keep": true}')
    (user / "my-notes.txt").write_text("not part of the release\n")
    (user / "venv").mkdir()
    (user / "venv" / "lib.py").write_text("x = 1\n")

    environ = {"RELAY_UPDATE_REPO": "o/r", "RELAY_UPDATE_BRANCH": "release"}
    cfg = config_mod.load_config(user, environ={**environ, "DATABASE_URL": "sqlite:///./data/database/agent.db"})

    def fake_head(_cfg):
        return {"sha": git(origin, "rev-parse", "refs/heads/release"), "signature_verified": False}

    def fake_raw(_cfg, sha, path):
        return subprocess.run(["git", "show", f"{sha}:{path}"], cwd=str(origin), capture_output=True, check=True).stdout

    def fake_download(_cfg, sha, dest):
        git_zip(origin, sha, dest)

    monkeypatch.setattr(github, "get_branch_head", fake_head)
    monkeypatch.setattr(github, "get_raw", fake_raw)
    monkeypatch.setattr(github, "download_archive", fake_download)

    class E:
        pass

    e = E()
    e.origin, e.work, e.user, e.cfg, e.sha1, e.db = origin, work, user, cfg, sha1, db
    e.publish = lambda files, **kw: publish(origin, work, files, **kw)
    e.log = []
    return e


def v11(**extra):
    files = release_files("1.1.0", versions=["1.1.0", "1.0.0"], extra={"frontend/package-lock.json": "{}\n", "backend/new.txt": "new file\n",
                                                                       "backend/app.txt": "app 1.1.0 new\n", **extra})
    return files


def test_zip_install_uses_the_git_free_channel(zenv):
    assert not (zenv.user / ".git").exists()
    assert service.channel_state(zenv.cfg) == {"enabled": True, "reason": None, "branch": "release", "mode": "archive"}
    assert service.status(zenv.cfg)["mode"] == "archive"


def test_copy_without_manifest_is_not_a_release(zenv):
    (zenv.user / "update-manifest.json").unlink()                      # e.g. a ZIP of the dev branch
    ch = service.channel_state(zenv.cfg)
    assert ch["enabled"] is False and ch["reason"] == "not_release" and ch["mode"] == "none"
    with pytest.raises(UpdateError) as ei:
        service.request_update(zenv.cfg)
    assert ei.value.code == "not_release"


def test_manifest_of_another_version_is_not_a_baseline(zenv):
    (zenv.user / "VERSION").write_text("9.9.9\n")
    assert service.channel_state(zenv.cfg)["reason"] == "not_release"


def test_git_free_check_reports_new_release(zenv):
    assert service.check(zenv.cfg, force=True)["update_available"] is False
    zenv.publish(v11())
    res = service.check(zenv.cfg, force=True)
    assert res["ok"] and res["update_available"] and res["latest"] == "1.1.0"


def test_git_free_update_replaces_only_release_files(zenv):
    new = zenv.publish(v11())
    pending = service.request_update(zenv.cfg, new)
    assert pending["mode"] == "archive" and pending["sha"] == new
    assert ar.release_zip_path(zenv.cfg, new).is_file()

    ap = applier_mod.Applier(zenv.cfg, zenv.log.append)
    ctx = ap.begin(pending)
    assert ctx.mode == "archive"
    assert (zenv.user / "backend" / "app.txt").read_text() == "app 1.1.0 new\n"      # changed
    assert (zenv.user / "backend" / "new.txt").read_text() == "new file\n"            # added
    assert not (zenv.user / "backend" / "old.txt").exists()                           # removed upstream
    assert ver.read_version(zenv.user) == "1.1.0"
    assert ar.installed_manifest(zenv.user)["version"] == "1.1.0"                     # the new baseline
    # what is not part of the release is never touched
    assert (zenv.user / ".env").read_text() == "SECRET_KEY=original-secret\n"
    assert (zenv.user / "my-notes.txt").read_text() == "not part of the release\n"
    assert (zenv.user / "venv" / "lib.py").is_file() and db_value(zenv.db) == "pl"
    assert not list(zenv.user.rglob(".relay-new-*"))                                   # no temp files left behind
    # the backup holds the configuration AND the replaced / deleted code
    b = ctx.backup_dir
    assert (b / "files" / ".env").read_text() == "SECRET_KEY=original-secret\n"
    assert (b / "code" / "backend" / "old.txt").read_text() == "going away\n"
    assert (b / "code" / "backend" / "app.txt").read_text() == "app 1.0.0\n"

    ap.finish(ctx)
    res = UpdateState(zenv.cfg).read_result()
    assert res["status"] == "success" and res["to_version"] == "1.1.0"
    assert UpdateState(zenv.cfg).read_pending() is None and ar.read_journal(zenv.cfg) is None
    assert not ar.release_dir(zenv.cfg).exists()
    assert whatsnew.whats_new(zenv.cfg)["entries"][0]["version"] == "1.1.0"
    # and it keeps working: a second update from the new baseline
    new2 = zenv.publish(release_files("1.2.0", versions=["1.2.0", "1.1.0", "1.0.0"], extra={"frontend/package-lock.json": "{}\n"}))
    ctx2 = applier_mod.Applier(zenv.cfg, zenv.log.append).begin(service.request_update(zenv.cfg, new2))
    assert ver.read_version(zenv.user) == "1.2.0" and not (zenv.user / "backend" / "new.txt").exists()
    assert ctx2.from_version == "1.1.0"


def test_git_free_local_modification_blocks_the_request(zenv):
    zenv.publish(v11())
    (zenv.user / "backend" / "app.txt").write_text("my edit\n")
    with pytest.raises(UpdateError) as ei:
        service.request_update(zenv.cfg)
    assert ei.value.code == "local_changes" and ei.value.extra["files"] == ["backend/app.txt"]
    assert UpdateState(zenv.cfg).read_pending() is None
    assert (zenv.user / "backend" / "app.txt").read_text() == "my edit\n"


def test_git_free_edit_made_after_the_request_blocks_the_apply_and_changes_nothing(zenv):
    new = zenv.publish(v11())
    pending = service.request_update(zenv.cfg, new)
    (zenv.user / "backend" / "app.txt").write_text("edited while the update was queued\n")
    with pytest.raises(UpdateError) as ei:
        applier_mod.Applier(zenv.cfg, zenv.log.append).begin(pending)
    assert ei.value.code == "local_changes"
    assert ver.read_version(zenv.user) == "1.0.0" and (zenv.user / "backend" / "old.txt").exists()
    assert not (zenv.user / "backend" / "new.txt").exists()


def test_git_free_generated_lock_file_never_blocks(zenv):
    zenv.publish(release_files("1.1.0", versions=["1.1.0", "1.0.0"], extra={"frontend/package-lock.json": '{"v": 2}\n'}))
    (zenv.user / "frontend" / "package-lock.json").write_text('{"v": "rewritten by npm"}\n')
    ctx = applier_mod.Applier(zenv.cfg, zenv.log.append).begin(service.request_update(zenv.cfg))
    assert (zenv.user / "frontend" / "package-lock.json").read_text() == '{"v": 2}\n' and ctx.to_version == "1.1.0"


def test_git_free_tampered_download_is_rejected(zenv):
    def tamper(m):
        m["files"]["backend/app.txt"] = "0" * 64
        m["files_digest"] = mf.files_digest(m["files"])
        return m
    zenv.publish(v11(), tamper=tamper)
    with pytest.raises(UpdateError) as ei:
        service.request_update(zenv.cfg)
    assert ei.value.code == "hash_mismatch"
    assert UpdateState(zenv.cfg).read_pending() is None and not ar.release_dir(zenv.cfg).exists()


def test_git_free_zip_that_differs_from_the_cdn_manifest_is_rejected(zenv, monkeypatch):
    zenv.publish(v11())
    other = json.loads(github.get_raw(zenv.cfg, git(zenv.origin, "rev-parse", "release"), "update-manifest.json"))
    other["files_digest"] = "f" * 64
    monkeypatch.setattr(github, "get_raw", lambda _c, _s, _p: json.dumps(other).encode())
    with pytest.raises(UpdateError) as ei:
        service.request_update(zenv.cfg)
    assert ei.value.code == "sha_mismatch" and UpdateState(zenv.cfg).read_pending() is None


def test_git_free_release_moved_downgrade_and_cancel(zenv):
    new = zenv.publish(v11())
    with pytest.raises(UpdateError) as ei:
        service.request_update(zenv.cfg, expected_sha="b" * 40)
    assert ei.value.code == "release_changed"
    service.request_update(zenv.cfg, new)
    assert ar.release_zip_path(zenv.cfg, new).is_file()
    service.cancel_pending(zenv.cfg)
    assert UpdateState(zenv.cfg).read_pending() is None and not ar.release_dir(zenv.cfg).exists()
    zenv.publish(release_files("1.0.0", extra={"backend/app.txt": "other\n", "frontend/package-lock.json": "{}\n", "backend/old.txt": "going away\n"}))
    with pytest.raises(UpdateError) as ei:
        service.request_update(zenv.cfg)
    assert ei.value.code == "not_newer"


def test_git_free_failed_step_rolls_back_code_and_configuration(zenv, monkeypatch):
    new = zenv.publish(v11(**{"requirements.txt": "pydantic\nsomething-new\n"}))
    pending = service.request_update(zenv.cfg, new)
    calls = []

    def fake_run(cmd, cwd, log, timeout=0):
        calls.append(cmd)
        if len(calls) > 1:
            return
        (zenv.user / ".env").write_text("SECRET_KEY=CORRUPTED\n")
        raise UpdateError("step_failed", "pip exploded")

    monkeypatch.setattr(applier_mod, "_run", fake_run)
    with pytest.raises(UpdateError) as ei:
        applier_mod.Applier(zenv.cfg, zenv.log.append).begin(pending)
    assert ei.value.code == "step_failed" and ei.value.extra["rolled_back"] is True
    assert ver.read_version(zenv.user) == "1.0.0"
    assert (zenv.user / "backend" / "app.txt").read_text() == "app 1.0.0\n"
    assert (zenv.user / "backend" / "old.txt").read_text() == "going away\n"          # the deleted file is back
    assert not (zenv.user / "backend" / "new.txt").exists()                          # the created file is gone
    assert (zenv.user / ".env").read_text() == "SECRET_KEY=original-secret\n"
    assert ar.installed_manifest(zenv.user)["version"] == "1.0.0"
    assert ar.read_journal(zenv.cfg) is None and UpdateState(zenv.cfg).read_pending() is None


def test_git_free_rollback_after_unhealthy_start(zenv):
    new = zenv.publish(v11())
    ap = applier_mod.Applier(zenv.cfg, zenv.log.append)
    ctx = ap.begin(service.request_update(zenv.cfg, new))
    (zenv.user / ".env").write_text("SECRET_KEY=changed-by-new-version\n")
    ap.rollback(ctx, "new version did not start")
    assert ver.read_version(zenv.user) == "1.0.0" and (zenv.user / "backend" / "old.txt").exists()
    assert (zenv.user / ".env").read_text() == "SECRET_KEY=original-secret\n"


def test_git_free_interrupted_update_is_rolled_back_on_next_start(zenv, monkeypatch):
    new = zenv.publish(v11())
    pending = service.request_update(zenv.cfg, new)

    def crash(*_a, **_k):
        raise KeyboardInterrupt()          # not an Exception: the apply cannot clean up after itself, like a power cut

    # write half of the files, then "lose power"
    real = ar._atomic_write
    count = {"n": 0}

    def flaky(dest, data, executable=False):
        count["n"] += 1
        if count["n"] == 2:
            crash()
        return real(dest, data, executable)

    monkeypatch.setattr(ar, "_atomic_write", flaky)
    with pytest.raises(KeyboardInterrupt):
        applier_mod.Applier(zenv.cfg, zenv.log.append).begin(pending)
    assert ar.read_journal(zenv.cfg) is not None                                      # the marker survived the crash
    monkeypatch.setattr(ar, "_atomic_write", real)

    assert applier_mod.Applier(zenv.cfg, zenv.log.append).recover_interrupted() is True
    assert ver.read_version(zenv.user) == "1.0.0" and (zenv.user / "backend" / "old.txt").exists()
    assert not (zenv.user / "backend" / "new.txt").exists()
    assert (zenv.user / "backend" / "app.txt").read_text() == "app 1.0.0\n"
    assert ar.read_journal(zenv.cfg) is None
    assert UpdateState(zenv.cfg).read_result()["status"] == "rolled_back"
    assert applier_mod.Applier(zenv.cfg, zenv.log.append).recover_interrupted() is False


# ---- reading hostile / unusual ZIPs
def make_zip(path: Path, entries: dict, symlink: str = ""):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)
            z.writestr(info, "/etc/passwd")


def test_zip_with_github_top_folder_is_unwrapped(tmp_path):
    make_zip(tmp_path / "a.zip", {"repo-release/VERSION": "1.0.0\n", "repo-release/backend/x.py": "x"})
    assert sorted(ar.read_release_zip(tmp_path / "a.zip").files) == ["VERSION", "backend/x.py"]
    make_zip(tmp_path / "b.zip", {"VERSION": "1.0.0\n", "update-manifest.json": "{}", "backend/x.py": "x"})
    assert "backend/x.py" in ar.read_release_zip(tmp_path / "b.zip").files               # no wrapper: kept as is


def test_zip_symlink_zip_slip_and_garbage_are_rejected(tmp_path):
    make_zip(tmp_path / "l.zip", {"r/VERSION": "1.0.0\n"}, symlink="r/evil")
    with pytest.raises(UpdateError) as ei:
        ar.read_release_zip(tmp_path / "l.zip")
    assert ei.value.code == "unsafe_tree"
    make_zip(tmp_path / "s.zip", {"update-manifest.json": "{}", "../outside.txt": "x"})
    with pytest.raises(UpdateError) as ei:
        ar.read_release_zip(tmp_path / "s.zip")
    assert ei.value.code == "unsafe_tree"
    (tmp_path / "g.zip").write_bytes(b"this is not a zip")
    with pytest.raises(UpdateError) as ei:
        ar.read_release_zip(tmp_path / "g.zip")
    assert ei.value.code == "archive_invalid"



# ---- the real supervisor process on a ZIP install
@pytest.fixture
def sup_zip_env(tmp_path, monkeypatch):
    origin, work, user = tmp_path / "origin.git", tmp_path / "work", tmp_path / "user"
    sha1 = publish(origin, work, supervisor_files("1.0.0"))
    first = tmp_path / "first.zip"
    git_zip(origin, sha1, first)
    with zipfile.ZipFile(first) as z:
        z.extractall(tmp_path / "unz")
    (tmp_path / "unz" / ("o-r-" + sha1[:7])).rename(user)
    (user / ".env").write_text("SECRET_KEY=original-secret\n")
    (user / "data" / "database").mkdir(parents=True)
    con = sqlite3.connect(user / "data" / "database" / "agent.db")
    con.execute("create table system_settings(key text, value text)")
    con.execute("insert into system_settings values('lang','pl')")
    con.commit()
    con.close()
    cfg = config_mod.load_config(user, environ={"RELAY_UPDATE_REPO": "o/r", "RELAY_UPDATE_BRANCH": "release"})
    monkeypatch.setattr(github, "get_branch_head", lambda _c: {"sha": git(origin, "rev-parse", "refs/heads/release"), "signature_verified": False})
    monkeypatch.setattr(github, "get_raw", lambda _c, sha, path: subprocess.run(["git", "show", f"{sha}:{path}"], cwd=str(origin), capture_output=True, check=True).stdout)
    monkeypatch.setattr(github, "download_archive", lambda _c, sha, dest: git_zip(origin, sha, dest))

    class S:
        pass
    s = S()
    s.origin, s.work, s.user, s.cfg = origin, work, user, cfg
    return s


def test_supervisor_applies_a_git_free_update_and_starts_new_version(sup_zip_env):
    s = sup_zip_env
    assert not (s.user / ".git").exists()
    new = publish(s.origin, s.work, supervisor_files("1.1.0", versions=["1.1.0", "1.0.0"]))
    service.request_update(s.cfg, new)
    port = free_port()
    proc = run_supervisor(s.user, port)
    ok = shutdown_when_up(port, "1.1.0", ready=lambda: (UpdateState(s.cfg).read_result() or {}).get("status") == "success")
    if not ok:
        os.killpg(proc.pid, 9)
    out = collect(proc)
    assert ok, out
    assert proc.returncode == 0 and "Update to 1.1.0 complete" in out, out
    assert ver.read_version(s.user) == "1.1.0" and ar.installed_manifest(s.user)["version"] == "1.1.0"
    assert (s.user / ".env").read_text() == "SECRET_KEY=original-secret\n"
    assert ar.read_journal(s.cfg) is None and not ar.release_dir(s.cfg).exists()


def test_supervisor_rolls_back_a_git_free_version_that_does_not_start(sup_zip_env):
    s = sup_zip_env
    new = publish(s.origin, s.work, supervisor_files("1.1.0", extra={"backend/CRASH": "x"}, versions=["1.1.0", "1.0.0"]))
    service.request_update(s.cfg, new)
    port = free_port()
    proc = run_supervisor(s.user, port)
    ok = shutdown_when_up(port, "1.0.0", ready=lambda: (UpdateState(s.cfg).read_result() or {}).get("status") == "rolled_back")
    if not ok:
        os.killpg(proc.pid, 9)
    out = collect(proc)
    assert ok, out
    assert "Health check failed" in out and "ROLLBACK" in out, out
    assert ver.read_version(s.user) == "1.0.0" and not (s.user / "backend" / "CRASH").exists()
    assert ar.installed_manifest(s.user)["version"] == "1.0.0"
    assert UpdateState(s.cfg).read_result()["error"]["code"] == "unhealthy" and ar.read_journal(s.cfg) is None
