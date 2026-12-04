"""Ghidra integration: tool layer (fake bridge), configuration / diagnostics, and an opt-in end-to-end test with a real Ghidra."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from backend.agent.tool_executor import ToolExecutor, get_tool_definitions
from backend.ghidra_bridge import manager as gm
from backend.ghidra_bridge.manager import GhidraConfig, GhidraError, find_install_dir, load_config, save_config
from backend.ghidra_bridge.tools import GHIDRA_TOOL_DEFINITIONS, GHIDRA_TOOL_NAMES, GhidraToolRunner, _ROUTES


class FakeBridge:
    running = True

    def __init__(self):
        self.calls = []

    async def call(self, cmd, args=None, timeout=0):
        self.calls.append((cmd, args, timeout))
        if cmd == "import_binary":
            return {"name": Path(args["path"]).name, "imported": True, "format": "PE", "functions": 12, "analysis": {"seconds": 1}}
        if cmd == "export_decompiled":
            return {"out_dir": args["out_dir"], "decompiled": 3}
        return {"ok": True, "cmd": cmd, "args": args}


def runner(tmp_path, enabled=True):
    fb = FakeBridge()
    return GhidraToolRunner("proj1", tmp_path, GhidraConfig(enabled=enabled, install_dir="/x"), bridge_factory=lambda: fb), fb


# ------------------------------------------------------------------------------------------------ tool definitions
def test_every_tool_is_routed_and_has_a_valid_schema():
    assert len(GHIDRA_TOOL_DEFINITIONS) == 23 and len({t.name for t in GHIDRA_TOOL_DEFINITIONS}) == 23
    for t in GHIDRA_TOOL_DEFINITIONS:
        assert t.name.startswith("ghidra_") and t.parameters["type"] == "object"
        assert set(t.parameters.get("required", [])) <= set(t.parameters["properties"])
    assert GHIDRA_TOOL_NAMES - set(_ROUTES) == {"ghidra_status", "ghidra_import"}


def test_tools_are_only_offered_when_enabled():
    base = len(get_tool_definitions())
    assert len(get_tool_definitions(ghidra_enabled=True)) == base + 23
    assert len(get_tool_definitions(ghidra_enabled=True, re_mode=True)) == base + 25   # + record_finding, update_plan_step
    assert not any(t.name.startswith("ghidra_") for t in get_tool_definitions())


# ------------------------------------------------------------------------------------------------ runner
async def test_calls_are_routed_to_worker_commands(tmp_path):
    r, fb = runner(tmp_path)
    await r.run("ghidra_decompile", {"target": "main"})
    await r.run("ghidra_externals", {"kind": "imports"})
    await r.run("ghidra_rename", {"target": "FUN_1", "new_name": "send"})
    assert [c[0] for c in fb.calls] == ["decompile", "list_externals", "rename"]
    assert fb.calls[2][1]["kind"] == "function"          # default kind


async def test_disabled_integration_is_refused_but_status_works(tmp_path):
    r, fb = runner(tmp_path, enabled=False)
    with pytest.raises(GhidraError, match="switched off"):
        await r.run("ghidra_decompile", {"target": "main"})
    assert not fb.calls


async def test_import_expands_folders_and_globs_and_skips_non_binaries(tmp_path):
    (tmp_path / "bin").mkdir()
    for n in ("scanner.dll", "ctl.exe", "readme.txt", "drv.sys"):
        (tmp_path / "bin" / n).write_bytes(b"MZ")
    r, fb = runner(tmp_path)
    out = await r.run("ghidra_import", {"paths": ["bin"]})
    assert sorted(i["name"] for i in out["imported"]) == ["ctl.exe", "drv.sys", "scanner.dll"]
    assert out["current_program"] and "hint" in out
    fb.calls.clear()
    out = await r.run("ghidra_import", {"paths": ["bin/*.sys"]})
    assert [i["name"] for i in out["imported"]] == ["drv.sys"]


async def test_workspace_jail_is_enforced(tmp_path):
    r, fb = runner(tmp_path)
    outside = tmp_path.parent / "secret.dll"
    outside.write_bytes(b"MZ")
    for bad in ("../secret.dll", str(outside)):
        with pytest.raises(Exception):
            await r.run("ghidra_import", {"paths": [bad]})
    with pytest.raises(Exception):
        await r.run("ghidra_export", {"out_dir": "../elsewhere"})
    with pytest.raises(Exception):
        await r.run("ghidra_run_script", {"script_path": "../evil.py"})
    assert not fb.calls


async def test_export_defaults_into_the_workspace_and_result_is_relative(tmp_path):
    r, fb = runner(tmp_path)
    out = await r.run("ghidra_export", {"program": "scanner.dll"})
    assert Path(fb.calls[0][1]["out_dir"]) == (tmp_path / "analysis" / "ghidra" / "scanner.dll" / "decompiled").resolve()
    assert out["out_dir"] == "analysis/ghidra/scanner.dll/decompiled"


async def test_no_binaries_gives_a_helpful_error(tmp_path):
    (tmp_path / "src").mkdir(); (tmp_path / "src" / "a.py").write_text("x")
    r, _ = runner(tmp_path)
    with pytest.raises(GhidraError, match="No binary files matched"):
        await r.run("ghidra_import", {"paths": ["src"]})


def test_arbitrary_scripts_need_approval_in_supervised_mode_only(tmp_path):
    ex = ToolExecutor(tmp_path)
    assert ex.check_requires_approval("ghidra_run_script", {}, "Supervised")
    assert not ex.check_requires_approval("ghidra_run_script", {}, "Autonomous")
    assert not ex.check_requires_approval("ghidra_decompile", {}, "Supervised")
    assert not ex.check_requires_approval("ghidra_rename", {}, "Supervised")     # edits the Ghidra DB only


async def test_executor_dispatches_to_ghidra_and_explains_when_disabled(tmp_path):
    r, fb = runner(tmp_path)
    assert (await ToolExecutor(tmp_path, ghidra=r).execute_tool("ghidra_functions", {"filter": "send"}))["cmd"] == "list_functions"
    with pytest.raises(ValueError, match="not enabled"):
        await ToolExecutor(tmp_path).execute_tool("ghidra_functions", {})


# ------------------------------------------------------------------------------------------------ configuration
def make_fake_install(root: Path, version="12.1.3") -> Path:
    (root / "Ghidra").mkdir(parents=True)
    (root / "Ghidra" / "application.properties").write_text(f"application.version={version}\napplication.java.min=21\n")
    return root


def test_install_dir_accepts_the_folder_or_its_parent(tmp_path):
    inst = make_fake_install(tmp_path / "ghidra_12.1.3_PUBLIC_2026" / "ghidra_12.1.3_PUBLIC")
    assert find_install_dir(str(inst)) == inst.resolve()
    assert find_install_dir(str(inst.parent)) == inst.resolve()
    assert find_install_dir(str(tmp_path / "nothing")) is None


def test_config_roundtrip_and_env_fallback(isolated_db, tmp_path, monkeypatch):
    inst = make_fake_install(tmp_path / "g")
    monkeypatch.delenv("GHIDRA_INSTALL_DIR", raising=False)
    monkeypatch.setattr(gm.settings, "ghidra_install_dir", "")      # settings may have captured the variable at import
    db = isolated_db()
    assert load_config(db).enabled is False
    cfg = save_config(db, {"install_dir": str(inst.parent), "enabled": True, "max_heap_mb": 4096})
    assert cfg.enabled and cfg.install_dir == str(inst.resolve()) and cfg.max_heap_mb == 4096
    assert save_config(db, {"enabled": False}).enabled is False       # an explicit choice in the UI wins ...
    monkeypatch.setenv("GHIDRA_INSTALL_DIR", str(inst))
    assert load_config(db).enabled is False
    db.close()
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.database.models import Base
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    Base.metadata.create_all(bind=engine)
    fresh = sessionmaker(bind=engine)()
    assert load_config(fresh).enabled is True                         # ... never configured, but an install is known: on
    fresh.close()


def test_diagnostics_explain_what_is_missing(tmp_path):
    diag = gm.diagnose(GhidraConfig(install_dir=str(tmp_path / "missing"), python=sys.executable))
    assert not diag["ready"]
    by_id = {c["id"]: c for c in diag["checks"]}
    assert not by_id["install"]["ok"] and "releases" in by_id["install"]["detail"]
    assert {"install", "java", "jdk", "pyghidra"} <= set(by_id)


# ------------------------------------------------------------------------------------------------ real Ghidra (opt-in)
GHIDRA = os.environ.get("GHIDRA_INSTALL_DIR")
real = pytest.mark.skipif(
    not (GHIDRA and find_install_dir(GHIDRA) and shutil.which("gcc") and shutil.which("javac")),
    reason="set GHIDRA_INSTALL_DIR (and have a JDK, pyghidra and gcc) to run the end-to-end Ghidra test")


@real
async def test_end_to_end_with_real_ghidra(tmp_path):
    src = tmp_path / "sample.c"
    src.write_text('#include <stdio.h>\nint checksum(const unsigned char*p,int n){int s=0;for(int i=0;i<n;i++)s=(s<<1)^p[i];return s;}\n'
                   'int send_packet(const char*m){printf("FIREWIRE_SEND %s\\n",m);return checksum((const unsigned char*)m,3);}\n'
                   'int main(void){return send_packet("abc")&1;}\n')
    subprocess.run(["gcc", "-O0", "-o", str(tmp_path / "sample"), str(src)], check=True)
    (tmp_path / "bin").mkdir(); shutil.move(str(tmp_path / "sample"), str(tmp_path / "bin" / "sample.bin"))

    cfg = GhidraConfig(enabled=True, install_dir=GHIDRA, projects_dir=str(tmp_path / "gp"), max_heap_mb=1536)
    r = GhidraToolRunner("it", tmp_path, cfg, bridge_factory=lambda: gm.ghidra_manager.bridge("it", cfg))
    try:
        imp = await r.run("ghidra_import", {"paths": ["bin"]})
        assert imp["imported"][0]["functions"] > 3 and not imp["imported"][0]["analysis"]["timed_out"]

        fns = await r.run("ghidra_functions", {"filter": "send_packet"})
        assert fns["items"][0]["name"] == "send_packet"
        code = await r.run("ghidra_decompile", {"target": "send_packet"})
        assert "checksum" in code["code"]
        strings = await r.run("ghidra_strings", {"filter": "FIREWIRE"})
        assert strings["items"] and strings["items"][0]["xrefs"]                      # string -> referencing function
        xr = await r.run("ghidra_xrefs", {"target": "checksum", "direction": "to"})
        assert any(x["function"] == "send_packet" for x in xr["to"])

        # edits to the Ghidra database are visible in the next decompilation
        await r.run("ghidra_rename", {"target": "checksum", "new_name": "fw_checksum"})
        await r.run("ghidra_comment", {"address": "send_packet", "text": "sends a packet", "type": "plate"})
        again = await r.run("ghidra_decompile", {"target": "send_packet"})
        assert "fw_checksum" in again["code"] and "sends a packet" in again["code"]

        # the whole API is reachable through scripts; errors roll back and are reported
        res = await r.run("ghidra_run_script", {"code": "result = currentProgram.getFunctionManager().getFunctionCount()"})
        assert res["result"] > 3
        with pytest.raises(GhidraError, match="boom"):
            await r.run("ghidra_run_script", {"code": "raise ValueError('boom')"})
        exp = await r.run("ghidra_export", {"max_functions": 10})
        assert (tmp_path / exp["out_dir"] / "INDEX.md").is_file() and (tmp_path / exp["out_dir"] / "ALL.c").is_file()

        # a bad request is reported, and the worker stays usable afterwards
        with pytest.raises(GhidraError, match="No function matches"):
            await r.run("ghidra_decompile", {"target": "does_not_exist"})
        assert (await r.run("ghidra_programs", {"action": "list"}))["programs"]

        # project state survives a worker restart (kill the process, call again)
        gm.ghidra_manager.bridge("it", cfg).kill()
        again = await r.run("ghidra_decompile", {"target": "send_packet"})
        assert "fw_checksum" in again["code"]
    finally:
        await gm.ghidra_manager.stop_all()


@real
async def test_a_call_that_exceeds_its_timeout_kills_the_worker_and_recovers(tmp_path):
    cfg = GhidraConfig(enabled=True, install_dir=GHIDRA, projects_dir=str(tmp_path / "gp"), max_heap_mb=1024)
    b = gm.ghidra_manager.bridge("timeout-it", cfg)
    try:
        assert (await b.call("ping", {}, timeout=300))["pong"]
        with pytest.raises(GhidraError, match="did not finish"):
            await b.call("ping", {}, timeout=0.0001)                  # far too short: the worker is stopped
        assert not b.running
        assert (await b.call("ping", {}, timeout=300))["pong"]       # ... and restarted transparently on the next call
    finally:
        await gm.ghidra_manager.stop_all()
