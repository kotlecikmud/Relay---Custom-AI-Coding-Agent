import time
from pathlib import Path

import pytest

from backend.context.repo_scanner import RepoScanner
from backend.tools.filesystem import FilesystemTools


@pytest.fixture
def big_repo(tmp_path: Path) -> Path:
    r = tmp_path
    for i in range(400):
        d = r / f"pkg{i % 20}" / f"sub{i % 5}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"mod{i}.py").write_text(f"class Thing{i}:\n    def run_{i}(self):\n        pass\n\ndef helper_{i}():\n    pass\n")
    (r / "auth").mkdir()
    (r / "auth" / "login_service.py").write_text("class LoginService:\n    def verify_password(self, pw):\n        return True\n")
    (r / "web").mkdir()
    (r / "web" / "cart.ts").write_text("export function addToCart(item) {}\nexport const removeFromCart = (id) => {}\nexport class CartStore {}\n")
    (r / "README.md").write_text("# demo")
    (r / "pyproject.toml").write_text("[project]\nname='x'")
    # things that must NOT be indexed
    (r / "myenv" / "lib").mkdir(parents=True)
    (r / "myenv" / "pyvenv.cfg").write_text("home=/usr")
    (r / "myenv" / "lib" / "site_dep.py").write_text("def dep(): pass")
    (r / ".venv" / "lib").mkdir(parents=True)
    (r / ".venv" / "lib" / "x.py").write_text("def x(): pass")
    (r / "node_modules" / "left-pad").mkdir(parents=True)
    (r / "node_modules" / "left-pad" / "index.js").write_text("function pad(){}")
    (r / ".git").mkdir()
    (r / ".git" / "HEAD").write_text("ref")
    (r / "logo.png").write_bytes(b"\x89PNG\x00\x00\x00")
    (r / "package-lock.json").write_text("{}")
    (r / "bundle.min.js").write_text("function a(){}")
    (r / "huge.py").write_text("x = 1\n" * 400_000)
    (r / ".gitignore").write_text("generated/\n*.gen.py\n")
    (r / "generated").mkdir()
    (r / "generated" / "g.py").write_text("def g(): pass")
    (r / "schema.gen.py").write_text("def s(): pass")
    return r


def test_scan_ignores_non_source(big_repo):
    m = RepoScanner(big_repo).scan()
    paths = {f.path for f in m.files}
    bad_prefixes = ("myenv/", ".venv/", "node_modules/", ".git/", "generated/")
    assert not [p for p in paths if p.startswith(bad_prefixes)]
    for p in ("logo.png", "package-lock.json", "bundle.min.js", "huge.py", "schema.gen.py"):
        assert p not in paths
    assert "auth/login_service.py" in paths and "README.md" in paths
    assert {"myenv", ".venv", "node_modules", ".git"} <= set(m.ignored_dir_names)


def test_scan_is_fast_and_extracts_symbols(big_repo):
    t0 = time.time()
    m = RepoScanner(big_repo).scan()
    assert time.time() - t0 < 5
    by = {f.path: f for f in m.files}
    assert "LoginService" in by["auth/login_service.py"].symbols
    assert "LoginService.verify_password" in by["auth/login_service.py"].symbols
    assert {"addToCart", "removeFromCart", "CartStore"} <= set(by["web/cart.ts"].symbols)
    assert "pyproject.toml" in m.key_files and "README.md" in m.key_files


def test_relevant_files_finds_the_right_module(big_repo):
    m = RepoScanner(big_repo).scan()
    assert m.relevant_files("password check in LoginService is broken")[0] == "auth/login_service.py"
    assert m.relevant_files("fix the cart: removeFromCart ignores the id")[0] == "web/cart.ts"
    assert m.relevant_files("Thing42 fails", limit=3)[0] == "pkg2/sub2/mod42.py"
    assert m.relevant_files("") == []


def test_render_respects_budget_and_mentions_focus(big_repo):
    m = RepoScanner(big_repo).scan()
    focus = m.relevant_files("LoginService password")
    text = m.render(focus_files=focus, max_chars=3000)
    assert len(text) <= 3300
    assert "auth/login_service.py" in text
    structure = text.split("Structure (folder: files [symbols]):")[1]
    assert "myenv/" not in structure and "node_modules/" not in structure and ".venv/" not in structure
    assert "Not scanned:" in text  # the model is told what was skipped


def test_scan_survives_unreadable_and_broken_files(tmp_path):
    (tmp_path / "broken.py").write_text("def (:\n")
    (tmp_path / "ok.py").write_text("def fine(): pass\n")
    m = RepoScanner(tmp_path).scan()
    by = {f.path: f for f in m.files}
    assert by["ok.py"].symbols == ["fine"]
    assert "broken.py" in by


# ---- filesystem tools on a large repo -------------------------------------------------
def test_list_dir_is_capped_and_hides_venv(big_repo):
    fs = FilesystemTools(big_repo)
    res = fs.list_dir(".", max_depth=4, max_entries=50)
    assert res["truncated"] and res["omitted_entries"] > 0

    names = {e["name"] for e in fs.list_dir(".", max_depth=1)["tree"]}
    assert not names & {"myenv", ".venv", "node_modules", ".git", "package-lock.json"}


def test_find_files_and_ranged_read(big_repo):
    fs = FilesystemTools(big_repo)
    found = fs.find_files("login")["files"]
    assert found == ["auth/login_service.py"]
    assert all(not f.startswith(("myenv", "node_modules")) for f in fs.find_files("*.py", max_results=1000)["files"])

    res = fs.read_file("pkg0/sub0/mod0.py", max_lines=2, start_line=4)
    assert res["start_line"] == 4 and res["end_line"] == 5 and "helper_0" in res["content"] and res["truncated"]


def test_read_file_refuses_binary(big_repo):
    with pytest.raises(ValueError):
        FilesystemTools(big_repo).read_file("logo.png")


def test_search_files_skips_venv(big_repo):
    res = FilesystemTools(big_repo).search_files("def dep")
    assert res["results"] == []
    res = FilesystemTools(big_repo).search_files("verify_password")
    assert [r["file"].replace("\\", "/") for r in res["results"]] == ["auth/login_service.py"]


# ---- search_files: regex auto-detect (the "transfer|przelew" case) ------------------------------
def test_search_alternation_is_treated_as_regex_and_case_insensitive(tmp_path):
    (tmp_path / "a.py").write_text("def Przelew_dialog(): pass\n")
    (tmp_path / "b.py").write_text("class TransferWindow: pass\nx = 1\n")
    (tmp_path / "c.py").write_text("nothing here\n")
    res = FilesystemTools(tmp_path).search_files("transfer|przelew")       # no is_regex flag given
    assert res["mode"] == "regex"
    assert {r["file"] for r in res["results"]} == {"a.py", "b.py"}
    assert {f["file"] for f in res["files_with_matches"]} == {"a.py", "b.py"}
    assert "hint" not in res


def test_search_literal_text_stays_literal_and_empty_result_gives_hint(tmp_path):
    (tmp_path / "a.py").write_text("print(a.b)\n")
    fs = FilesystemTools(tmp_path)
    assert fs.search_files("print(a.b)")["mode"] == "literal" and fs.search_files("print(a.b)")["results"]
    miss = fs.search_files("zzz_not_there")
    assert miss["results"] == [] and "Do not repeat" in miss["hint"]
    assert fs.search_files("def (broken|x", is_regex=True)["mode"] == "literal"   # invalid regex falls back, no crash


def test_one_noisy_file_cannot_hide_other_files(tmp_path):
    (tmp_path / "noisy.py").write_text("target\n" * 200)
    (tmp_path / "other.py").write_text("target\n")
    res = FilesystemTools(tmp_path).search_files("target")
    files = [r["file"] for r in res["results"]]
    assert files.count("noisy.py") <= 5 and "other.py" in files


async def test_slow_tool_does_not_block_the_event_loop(tmp_path, monkeypatch):
    import asyncio, time
    from backend.agent.tool_executor import ToolExecutor
    ex = ToolExecutor(tmp_path)
    monkeypatch.setattr(ex.fs, "search_files", lambda **kw: (time.sleep(0.4), {"results": []})[1])
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.02); ticks += 1

    task = asyncio.create_task(ticker())
    await ex.execute_tool("search_files", {"pattern": "x"})
    task.cancel()
    assert ticks >= 10          # loop kept running while the search was busy (would be ~0 if it blocked)
