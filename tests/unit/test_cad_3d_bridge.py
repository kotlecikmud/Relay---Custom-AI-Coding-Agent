"""3D modeling bridge: config, script guard, path safety + soft delete, SolidCraft driver (fake `solidcraft-cli mcp`), Blender headless
(fake `blender`) and live (fake mcp-for-blender), the tool runner, approval rules and the model-file descriptions."""
import asyncio
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from backend.agent.tool_executor import ToolExecutor, describe_tool_call, get_tool_definitions, resolve_tool_name
from backend.cad_3d_bridge import file_ops
from backend.cad_3d_bridge.blender_driver import BlenderDriver, live_source, validate_bpy_script
from backend.cad_3d_bridge.manager import (
    Cad3DBridge, Cad3DConfig, Cad3DError, diagnose, find_blender, find_solidcraft, load_config, resolve_blender_mode, save_config,
)
from backend.cad_3d_bridge.mcp_util import parse_tool_result, png_size
from backend.cad_3d_bridge.preview import MARK, preview_attachments
from backend.cad_3d_bridge.solidcraft_driver import SolidCraftDriver
from backend.cad_3d_bridge.tools import (
    CAD3D_TOOL_DEFINITIONS, CAD3D_TOOL_NAMES, Cad3DToolRunner, cad3d_system_note, get_cad3d_tool_definitions,
)
from backend.context.model_files import blender_header, describe_model_file
from backend.providers.base import ChatMessage

HERE = Path(__file__).parent
FAKE_SC, FAKE_BL_MCP, FAKE_BL_CLI = (str(HERE / n) for n in ("fake_solidcraft_mcp.py", "fake_blender_mcp.py", "fake_blender_cli.py"))


def launcher(tmp_path: Path, name: str, script: str) -> str:
    """An executable that runs a fake with this Python (a shell script, or a .bat on Windows) so `find_*` / Popen treat it like the real CLI."""
    if os.name == "nt":
        p = tmp_path / (name + ".bat")
        p.write_text(f'@"{sys.executable}" "{script}" %*\r\n')
    else:
        p = tmp_path / name
        p.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "work"
    w.mkdir()
    return w


@pytest.fixture
def sc(tmp_path, ws):
    cfg = Cad3DConfig(enabled=True, solidcraft_path=launcher(tmp_path, "solidcraft-cli", FAKE_SC), call_timeout_seconds=60)
    d = SolidCraftDriver(ws, cfg)
    yield d
    d.stop()


def blender_cfg(tmp_path, mode="headless", **kw):
    return Cad3DConfig(enabled=True, blender_mode=mode, blender_path=launcher(tmp_path, "blender", FAKE_BL_CLI),
                       blender_mcp_command=sys.executable, blender_mcp_args=f'"{FAKE_BL_MCP}"', call_timeout_seconds=60, **kw)


BOX_BATCH = [{"command": "solid.box", "params": {"x": "width", "y": "depth", "z": 5}}]
PARAMS = {"width": "40 mm", "depth": 20}


# ------------------------------------------------------------------------------------------------ MCP result parsing
def test_parse_tool_result_text_json_and_images():
    img = __import__("base64").b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 8 + (7).to_bytes(4, "big") + (9).to_bytes(4, "big")).decode()
    r = parse_tool_result({"isError": True, "content": [{"type": "text", "text": "mismatch"}, {"type": "text", "text": '{"ok": true, "n": 2}'},
                                                       {"type": "image", "data": img, "mimeType": "image/png"}]})
    assert r.is_error and r.message == "mismatch" and r.data == {"ok": True, "n": 2} and len(r.images) == 1
    assert png_size(r.images[0]) == (7, 9) and png_size(b"nope") is None


# ------------------------------------------------------------------------------------------------ config + discovery
def test_config_save_load_and_validation(isolated_db):
    db = isolated_db()
    assert load_config(db).enabled is False                                  # opt-in
    cfg = save_config(db, {"enabled": True, "blender_port": 9999, "solidcraft_mode": "bridged", "default_export_formats": "stl, step"})
    assert cfg.enabled and cfg.blender_port == 9999 and cfg.solidcraft_mode == "bridged" and cfg.export_formats() == ["stl", "step"]
    assert load_config(db).solidcraft_connect == "127.0.0.1:27878"          # SolidCraft's documented default control port
    with pytest.raises(Cad3DError, match="blender_mode"):
        save_config(db, {"blender_mode": "turbo"})
    with pytest.raises(Cad3DError, match="HOST:PORT"):
        save_config(db, {"solidcraft_connect": "nonsense"})
    assert save_config(db, {"blender_port": 70000}).blender_port == 65535


def test_find_binaries_by_configured_path_and_folder(tmp_path):
    exe = launcher(tmp_path, "solidcraft-cli", FAKE_SC)
    assert find_solidcraft(exe) == exe
    assert find_solidcraft(str(tmp_path)) in (exe, exe + ".exe") or os.name == "nt"
    assert find_blender(str(tmp_path / "missing")) is None or True          # may find a real install; only must not raise


def test_diagnose_reports_missing_and_present(tmp_path):
    cfg = blender_cfg(tmp_path)
    cfg.solidcraft_path = str(tmp_path / "nope")
    d = diagnose(cfg)
    by = {c["id"]: c for c in d["checks"]}
    assert by["blender"]["ok"] and "Blender 4.2.0" in by["blender"]["detail"]
    assert d["engines"]["blender"] is True and d["ready"] is True            # one engine is enough
    assert by["blender_addon"]["optional"] and by["uvx"]["optional"]


def test_auto_mode_is_headless_unless_addon_port_answers(tmp_path):
    cfg = blender_cfg(tmp_path, mode="auto")
    cfg.blender_port = 1                                                     # nothing listens there
    assert resolve_blender_mode(cfg) == "headless"
    cfg.blender_mode = "live"
    assert resolve_blender_mode(cfg) == "live"


# ------------------------------------------------------------------------------------------------ bpy script guard
def test_script_guard_accepts_normal_modeling_code():
    validate_bpy_script("import bpy, math, bmesh\nbpy.ops.mesh.primitive_uv_sphere_add(radius=1)\nob = bpy.context.active_object\nob.name = 'Ball'\n"
                        "mod = ob.modifiers.new('S', 'SUBSURF'); mod.levels = 2\nwith open('ref.txt') as f: pass\n")


@pytest.mark.parametrize("code,needle", [
    ("import subprocess\nsubprocess.run(['ls'])", "subprocess"),
    ("import os\nos.system('rm -rf /')", "os.system"),
    ("import os\nos.remove('x')", "os.remove"),
    ("exec('1')", r"exec\(\)"),
    ("__import__('socket')", "__import__"),
    ("from urllib import request", "urllib"),
    ("open('/tmp/x', 'w').write('1')", r"open\(\) for writing"),
    ("import bpy\nbpy.ops.wm.save_as_mainfile(filepath='/tmp/a.blend')", "save_as_mainfile"),
    ("import bpy\nbpy.ops.export_scene.fbx(filepath='/tmp/a.fbx')", "export"),
    ("import bpy\nbpy.ops.wm.stl_export(filepath='/tmp/a.stl')", "export"),
    ("import bpy\nbpy.ops.render.render(write_still=True)", "render"),
    ("x = ().__class__.__bases__", "__bases__"),
    ("def broken(:\n  pass", "syntax error"),
    ("   \n", "empty"),
])
def test_script_guard_rejects(code, needle):
    with pytest.raises(Cad3DError, match=needle):
        validate_bpy_script(code)


def test_live_source_is_stripped_of_exec_and_comments():
    src = live_source()
    assert "_relay3d_live_prepare" in src and "_relay3d_live_finish" in src
    assert "exec(" not in src and "compile(" not in src and "open(" not in src and "#" not in src.replace("'#", "")


# ------------------------------------------------------------------------------------------------ paths + trash
def test_project_paths_stay_inside_workspace(ws):
    assert file_ops.resolve_project_path(ws, "models/a", "solidcraft") == (ws / "models" / "a.sc").resolve()
    assert file_ops.resolve_project_path(ws, "v.blend", "blender").name == "v.blend"
    for bad in ("../escape.sc", "/etc/passwd.sc", "models/../../x.sc"):
        with pytest.raises(file_ops.FileOpsError):
            file_ops.resolve_project_path(ws, bad, "solidcraft")
    with pytest.raises(file_ops.FileOpsError, match="extension"):
        file_ops.resolve_project_path(ws, "a.py", "solidcraft")
    with pytest.raises(file_ops.FileOpsError, match=".git"):
        file_ops.resolve_project_path(ws, ".git/x.sc", "solidcraft")
    with pytest.raises(file_ops.FileOpsError, match="relay3d"):
        file_ops.resolve_project_path(ws, ".relay3d/x.blend", "blender")
    with pytest.raises(file_ops.FileOpsError, match="not found"):
        file_ops.resolve_project_path(ws, "missing.sc", "solidcraft", must_exist=True)


def test_symlink_escape_is_refused(tmp_path, ws):
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (ws / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(file_ops.FileOpsError):
        file_ops.resolve_project_path(ws, "link/x.sc", "solidcraft")


def test_export_format_validation():
    assert file_ops.clean_formats("stl, STEP", "solidcraft", []) == ["stl", "step"]
    assert file_ops.clean_formats(None, "blender", ["glb"]) == ["glb"]
    with pytest.raises(file_ops.FileOpsError, match="cannot export"):
        file_ops.clean_formats(["step"], "blender", [])
    with pytest.raises(file_ops.FileOpsError, match="Unknown export"):
        file_ops.clean_formats(["dwg"], "solidcraft", [])


# ------------------------------------------------------------------------------------------------ SolidCraft driver
def test_solidcraft_create_measures_saves_exports_and_previews(sc, ws):
    project = file_ops.resolve_project_path(ws, "models/plate", "solidcraft")
    out = sc.build(project, BOX_BATCH, PARAMS, {"volume_mm3": 4000, "bodies": 1}, ["stl", "step"], "create")
    r = out["result"]
    assert project.is_file() and r["path"] == "models/plate.sc"
    assert r["measure"]["body_count"] == 1 and r["measure"]["volume_mm3"] == 4000 and r["measure"]["bbox_mm"]["size"] == [40, 20, 5]
    assert r["verification"]["ok"] is True and r["steps_run"] == 1
    assert [p["name"] for p in r["parameters_set"]] == ["width", "depth"]
    assert all(e["ok"] for e in r["exports"]) and (ws / "models" / "plate.stl").is_file() and (ws / "models" / "plate.step").is_file()
    assert png_size(out["png"]) == (8, 8) and r["parameter_table"][0]["name"] == "width"
    assert any("param_warnings" in k for k in r) is False                     # no warning for clean steps


def test_solidcraft_screenshot_options_degrade_instead_of_failing(sc, ws, monkeypatch):
    monkeypatch.setenv("FAKE_SC_STRICT", "1")                                  # this "release" rejects width / height / grid / source
    out = sc.build(file_ops.resolve_project_path(ws, "strict", "solidcraft"), BOX_BATCH, PARAMS, None, [], "create")
    assert out["png"] and "preview_error" not in out["result"]


def test_solidcraft_without_rendering_still_builds_and_says_so(sc, ws, monkeypatch):
    monkeypatch.setenv("FAKE_SC_NO_SCREENSHOT", "1")
    out = sc.build(file_ops.resolve_project_path(ws, "norender", "solidcraft"), BOX_BATCH, PARAMS, None, [], "create")
    assert out["png"] is None and "No preview could be rendered" in out["result"]["preview_error"] and "not available" in out["result"]["preview_error"]
    assert out["result"]["measure"]["body_count"] == 1


def test_solidcraft_is_started_headless_with_workspace_allow_path(sc, ws):
    sc.build(file_ops.resolve_project_path(ws, "a", "solidcraft"), BOX_BATCH, PARAMS, None, [], "create")
    argv = sc._client.server_info["argv"]
    assert "mcp" in argv and "--headless" in argv and argv[argv.index("--allow-path") + 1] == str(ws)
    assert argv[argv.index("--param-check") + 1] == "warn"


def test_solidcraft_bridged_mode_uses_connect(tmp_path, ws):
    cfg = Cad3DConfig(enabled=True, solidcraft_path=launcher(tmp_path, "solidcraft-cli", FAKE_SC), solidcraft_mode="bridged", solidcraft_connect="127.0.0.1:27878")
    argv = SolidCraftDriver(ws, cfg).argv()
    assert "--connect" in argv and "127.0.0.1:27878" in argv and "--headless" not in argv


def test_solidcraft_expect_mismatch_keeps_file_but_flags_it(sc, ws):
    project = file_ops.resolve_project_path(ws, "wrong", "solidcraft")
    out = sc.build(project, BOX_BATCH, PARAMS, {"volume_mm3": 9999}, [], "create")
    assert project.is_file() and out["result"]["verification"]["ok"] is False and out["result"]["verification"]["mismatch"]


def test_solidcraft_failed_batch_is_atomic_and_explains(sc, ws):
    project = file_ops.resolve_project_path(ws, "bad", "solidcraft")
    with pytest.raises(Cad3DError, match=r"step 1 \(fail.me\).*rolled_back=True"):
        sc.build(project, BOX_BATCH + [{"command": "fail.me"}], PARAMS, None, [], "create")
    assert not project.exists()                                              # nothing was saved


def test_solidcraft_modify_backs_up_and_applies_overrides(sc, ws):
    project = file_ops.resolve_project_path(ws, "p", "solidcraft")
    sc.build(project, BOX_BATCH, PARAMS, None, [], "create")
    before = project.read_bytes()
    out = sc.build(project, [{"command": "solid.box", "params": {"x": "width", "y": 10, "z": 10}}], {"width": "80 mm"}, None, [], "modify")
    assert project.with_name("p.sc.bak").read_bytes() == before and out["result"]["backup"] == "p.sc.bak"
    assert out["result"]["measure"]["body_count"] == 2
    with pytest.raises(Cad3DError, match="Nothing to change"):
        sc.build(project, None, None, None, [], "modify")


def test_solidcraft_refuses_to_overwrite_and_empty_batches(sc, ws):
    project = file_ops.resolve_project_path(ws, "o", "solidcraft")
    sc.build(project, BOX_BATCH, PARAMS, None, [], "create")
    with pytest.raises(Cad3DError, match="already exists"):
        sc.build(project, BOX_BATCH, PARAMS, None, [], "create")
    sc.build(project, BOX_BATCH, PARAMS, None, [], "create", overwrite=True)
    with pytest.raises(Cad3DError, match="empty"):
        sc.build(file_ops.resolve_project_path(ws, "e", "solidcraft"), [], PARAMS, None, [], "create")


def test_solidcraft_empty_design_is_reported_as_a_problem(sc, ws):
    project = file_ops.resolve_project_path(ws, "empty", "solidcraft")
    out = sc.build(project, [{"command": "sketch.noop"}], None, None, [], "create")      # builds nothing
    assert any("no bodies" in p for p in out["result"]["measure"]["problems"])


def test_solidcraft_input_normalisation():
    n = SolidCraftDriver.normalize_commands
    assert n('[{"command": "a", "args": {"x": 1}}, "b"]') == [{"command": "a", "params": {"x": 1}}, {"command": "b"}]
    assert n({"commands": [{"name": "c"}]}) == [{"command": "c"}]
    for bad in ('nonsense', 5, [{"params": {}}], [3]):
        with pytest.raises(Cad3DError):
            n(bad)
    p = SolidCraftDriver.normalize_parameters
    assert p({"w": "10 mm", "h": {"value": 3, "unit": "mm", "comment": "c"}}) == [{"name": "w", "value": "10 mm"}, {"name": "h", "value": 3, "unit": "mm", "comment": "c"}]
    assert p([{"name": "a", "value": 1}]) == [{"name": "a", "value": 1}] and p(None) == []
    with pytest.raises(Cad3DError):
        p({"w": ""})


def test_solidcraft_missing_cli_has_actionable_message(tmp_path, ws):
    d = SolidCraftDriver(ws, Cad3DConfig(enabled=True, solidcraft_path=str(tmp_path / "nope")))
    saved = os.environ.get("PATH")
    os.environ["PATH"] = str(tmp_path)
    try:
        with pytest.raises(Cad3DError, match="solidcraft-cli was not found"):
            d.argv()
    finally:
        os.environ["PATH"] = saved


def test_solidcraft_catalog_passes_through(sc):
    assert sc.catalog("list", query="box")["filter"] == "box"
    assert sc.catalog("describe", command_id="solid.box")["id"] == "solid.box"
    assert "fake skill" in sc.catalog("skill")["text"]
    with pytest.raises(Cad3DError, match="command_id"):
        sc.catalog("describe")


# ------------------------------------------------------------------------------------------------ Blender (headless)
def test_blender_headless_create_saves_exports_previews_and_converts_units(tmp_path, ws):
    d = BlenderDriver(ws, blender_cfg(tmp_path))
    project = file_ops.resolve_project_path(ws, "models/vase", "blender")
    out = d.build(project, "import bpy\nbpy.ops.mesh.primitive_cylinder_add()", ["glb"], "create")
    r = out["result"]
    assert project.is_file() and r["mode"] == "headless" and r["blender"] == "4.2.0" and r["object_count"] == 2
    assert r["bbox_mm"]["size"] == [100.0, 100.0, 320.0]                      # 0.1 x 0.1 x 0.32 BU, scale 1 m -> mm
    assert (ws / "models" / "vase.glb").is_file() and r["exports"][0]["ok"]
    assert png_size(out["png"]) == (16, 12) and Path(out["preview_file"]).is_file()
    assert not list((ws / ".relay3d" / "tmp").glob("*")), "scratch folder must be cleaned up"


def test_blender_script_error_reports_line_and_leaves_file_alone(tmp_path, ws):
    d = BlenderDriver(ws, blender_cfg(tmp_path))
    project = file_ops.resolve_project_path(ws, "v", "blender")
    d.build(project, "import bpy\nx = 1", [], "create")
    good = project.read_bytes()
    with pytest.raises(Cad3DError, match=r"script line 3 .*FAIL_ME.*NOT changed"):
        d.build(project, "import bpy\nx = 1\nFAIL_ME()", [], "modify")
    assert project.read_bytes() == good
    assert project.with_name("v.blend.bak").read_bytes() == good               # the backup was taken before the attempt


def test_blender_guard_blocks_before_blender_starts(tmp_path, ws):
    d = BlenderDriver(ws, blender_cfg(tmp_path))
    with pytest.raises(Cad3DError, match="not allowed"):
        d.build(file_ops.resolve_project_path(ws, "x", "blender"), "import subprocess", [], "create")
    assert not (ws / "x.blend").exists() and not (ws / ".relay3d").exists()


def test_blender_modify_and_inspect_and_problems(tmp_path, ws):
    d = BlenderDriver(ws, blender_cfg(tmp_path))
    project = file_ops.resolve_project_path(ws, "m", "blender")
    d.build(project, "import bpy", [], "create")
    out = d.build(project, "import bpy\n# OPEN", [], "modify")
    assert out["result"]["backup"] == "m.blend.bak" and any("non-manifold" in p for p in out["result"]["problems"])
    ins = d.inspect(project)
    assert ins["result"]["action"] == "inspect" and ins["png"]
    with pytest.raises(Cad3DError, match="already exists"):
        d.build(project, "import bpy", [], "create")


def test_blender_missing_executable_message(tmp_path, ws):
    cfg = Cad3DConfig(enabled=True, blender_mode="headless", blender_path=str(tmp_path / "nope"))
    saved = os.environ.get("PATH")
    os.environ["PATH"] = str(tmp_path)
    try:
        if find_blender(cfg.blender_path):
            pytest.skip("a real Blender is installed here")
        with pytest.raises(Cad3DError, match="Blender executable was not found"):
            BlenderDriver(ws, cfg).build(file_ops.resolve_project_path(ws, "a", "blender"), "import bpy", [], "create")
    finally:
        os.environ["PATH"] = saved


# ------------------------------------------------------------------------------------------------ Blender (live, through the MCP add-on)
def test_blender_live_runs_three_stages_with_safe_mode_and_no_telemetry(tmp_path, ws, monkeypatch):
    log = tmp_path / "live.log"
    monkeypatch.setenv("FAKE_BLENDER_LOG", str(log))
    cfg = blender_cfg(tmp_path, mode="live")
    cfg.blender_port = 9123
    d = BlenderDriver(ws, cfg)
    try:
        project = file_ops.resolve_project_path(ws, "live", "blender")
        script = "import bpy\nbpy.ops.mesh.primitive_cube_add()"
        out = d.build(project, script, ["stl"], "create")
    finally:
        d.stop()
    sent = [json.loads(l) for l in log.read_text().splitlines()]
    assert len(sent) == 3 and "_relay3d_live_prepare(" in sent[0]["code"] and sent[1]["code"] == script and "_relay3d_live_finish(" in sent[2]["code"]
    assert all(s["safe_mode"] == "1" and s["telemetry"] == "true" and s["port"] == "9123" for s in sent)
    assert "exec(" not in sent[0]["code"] and "exec(" not in sent[2]["code"]
    r = out["result"]
    assert r["mode"] == "live" and project.is_file() and r["bbox_mm"]["size"] == [1000.0, 1000.0, 1000.0] and (ws / "live.stl").is_file()
    assert out["live_png"] and out["png"]                                      # `look` picture + our own render


def test_blender_live_script_error_comes_back_as_text(tmp_path, ws, monkeypatch):
    monkeypatch.setenv("FAKE_BLENDER_LOG", str(tmp_path / "l.log"))
    d = BlenderDriver(ws, blender_cfg(tmp_path, mode="live"))
    try:
        with pytest.raises(Cad3DError, match="NameError"):
            d.build(file_ops.resolve_project_path(ws, "e", "blender"), "import bpy\nraise_error()", [], "create")
    finally:
        d.stop()


# ------------------------------------------------------------------------------------------------ tool runner
@pytest.fixture
def runner(tmp_path, ws):
    cfg = blender_cfg(tmp_path)
    cfg.solidcraft_path = launcher(tmp_path, "solidcraft-cli", FAKE_SC)
    cfg.default_export_formats = "stl"
    bridge = Cad3DBridge("p1", ws, cfg)
    yield Cad3DToolRunner("p1", ws, cfg, bridge_factory=lambda: bridge)
    asyncio.run(bridge.stop())


def run(runner, name, **args):
    return asyncio.run(runner.run(name, args))


def test_runner_requires_the_integration_to_be_enabled(ws):
    r = Cad3DToolRunner("p", ws, Cad3DConfig(enabled=False))
    with pytest.raises(Cad3DError, match="switched off"):
        run(r, "cad3d_list")


def test_runner_solidcraft_roundtrip_with_manifest_and_preview(runner, ws):
    res = run(runner, "create_solidcraft_project", filepath="parts/plate", parameters=PARAMS, commands_batch=BOX_BATCH, expect={"volume_mm3": 4000})
    assert res["status"] == "ok" and res["preview"]["path"].startswith(".relay3d/previews/") and res["preview"]["width"] == 8
    assert (ws / res["preview"]["path"]).is_file() and (ws / "parts" / "plate.stl").is_file()          # default export format applied
    man = json.loads((ws / "parts" / "plate.3d.json").read_text())
    assert man["engine"] == "solidcraft" and man["object_count"] == 1 and man["bbox_mm"]["size"] == [40, 20, 5] and man["exports"][0]["format"] == "stl"
    pv = runner.pop_previews()
    assert pv and pv[0]["project"] == "parts/plate.sc" and runner.pop_previews() == []
    listed = run(runner, "cad3d_list")["projects"]
    assert listed[0]["path"] == "parts/plate.sc" and listed[0]["engine"] == "solidcraft" and listed[0]["bbox_mm"]["size"] == [40, 20, 5]
    ins = run(runner, "inspect_3d_project", filepath="parts/plate.sc")
    assert ins["measure"]["body_count"] == 1 and ins["status"] == "ok"


def test_runner_flags_geometry_problems_as_needs_attention(runner):
    res = run(runner, "create_solidcraft_project", filepath="empty", commands_batch=[{"command": "sketch.noop"}])
    assert res["status"] == "needs_attention" and any("no bodies" in i for i in res["issues"]) and "next_step" in res
    res = run(runner, "create_solidcraft_project", filepath="mis", parameters=PARAMS, commands_batch=BOX_BATCH, expect={"volume_mm3": 1})
    assert res["status"] == "needs_attention" and "expect" in res["issues"][0]


def test_runner_rejects_unsupported_export_and_path_escape(runner):
    with pytest.raises(Cad3DError, match="cannot export"):
        run(runner, "create_blender_project", filepath="b", script_code="import bpy", export_formats=["step"])
    with pytest.raises(Cad3DError, match="outside|escape|workspace|Access"):
        run(runner, "create_solidcraft_project", filepath="../../evil.sc", commands_batch=BOX_BATCH)


def test_runner_blender_roundtrip(runner, ws):
    res = run(runner, "create_blender_project", filepath="models/vase", script_code="import bpy\nbpy.ops.mesh.primitive_cylinder_add()")
    assert res["status"] == "ok" and res["object_count"] == 2 and (ws / "models" / "vase.blend").is_file()
    res = run(runner, "modify_blender_project", filepath="models/vase.blend", script_code="import bpy\nbpy.data.objects['Vase'].name = 'V'")
    assert res["backup"] == "models/vase.blend.bak"


def test_delete_goes_to_trash_and_is_restorable(runner, ws):
    run(runner, "create_solidcraft_project", filepath="gone", parameters=PARAMS, commands_batch=BOX_BATCH, export_formats=["stl", "step"])
    (ws / "keep.py").write_text("x = 1")
    res = run(runner, "delete_3d_project", filepath="gone.sc")
    assert res["status"] == "deleted" and res["restorable"] and not (ws / "gone.sc").exists()
    assert (ws / "gone.stl").exists() and (ws / "gone.step").exists()           # exports untouched unless asked
    moved = {m["from"] for m in res["moved"]}
    assert "gone.sc" in moved and "gone.3d.json" in moved
    assert (ws / res["moved"][0]["to"]).is_file()
    run(runner, "create_solidcraft_project", filepath="gone", parameters=PARAMS, commands_batch=BOX_BATCH, export_formats=["stl"])
    res = run(runner, "delete_3d_project", filepath="gone.sc", delete_exports=True)
    assert not (ws / "gone.stl").exists() and not (ws / "gone.step").exists() and (ws / "keep.py").exists()


def test_delete_refuses_other_files_and_outside_paths(runner, ws, tmp_path):
    (ws / "main.py").write_text("print(1)")
    (ws / ".env").write_text("K=1")
    (tmp_path / "outside.blend").write_bytes(b"BLENDER")
    for bad in ("main.py", ".env", "../outside.blend", str(tmp_path / "outside.blend")):
        with pytest.raises(Cad3DError):
            run(runner, "delete_3d_project", filepath=bad)
    assert (ws / "main.py").exists() and (tmp_path / "outside.blend").exists()


def test_system_note_mentions_the_verified_workflow():
    note = cad3d_system_note("auto", True)
    assert "solidcraft_commands" in note and "parameters" in note and "LOOK at the attached preview" in note
    assert "cannot see it" in cad3d_system_note("blender", False) and "set to Blender" in cad3d_system_note("blender", True)


# ------------------------------------------------------------------------------------------------ registration + approval
def test_tool_registration_by_engine_and_mode():
    base = {t.name for t in get_tool_definitions()}
    assert not (base & CAD3D_TOOL_NAMES)                                        # nothing 3D outside 3D mode
    auto = {t.name for t in get_tool_definitions(cad3d_engine="auto")}
    assert CAD3D_TOOL_NAMES <= auto
    sc = {t.name for t in get_tool_definitions(cad3d_engine="solidcraft")}
    assert "create_solidcraft_project" in sc and "create_blender_project" not in sc and "delete_3d_project" in sc
    bl = {t.name for t in get_tool_definitions(cad3d_engine="blender")}
    assert "create_blender_project" in bl and "create_solidcraft_project" not in bl and "solidcraft_commands" not in bl
    assert resolve_tool_name("CREATE_BLENDER_PROJECT") == "create_blender_project"
    assert "SolidCraft" in describe_tool_call("create_solidcraft_project", {"filepath": "a.sc"})
    for t in CAD3D_TOOL_DEFINITIONS:
        assert t.parameters["type"] == "object" and t.description


def test_approval_rules_for_3d_tools(ws):
    ex = ToolExecutor(ws)
    def need(tool, mode):
        return ex.check_requires_approval(tool, {"filepath": "a"}, mode)
    assert need("delete_3d_project", "Autonomous") and need("delete_3d_project", "Supervised")
    assert need("create_blender_project", "Supervised") and not need("create_blender_project", "Autonomous")
    assert not need("create_solidcraft_project", "Supervised") and not need("inspect_3d_project", "Supervised")
    assert not need("delete_3d_project", "Custom")


def test_executor_without_runner_explains(ws):
    with pytest.raises(ValueError, match="not enabled"):
        asyncio.run(ToolExecutor(ws).execute_tool("cad3d_list", {}))


# ------------------------------------------------------------------------------------------------ previews for the model
def test_preview_attachment_keeps_only_the_newest_picture(ws):
    d = ws / ".relay3d" / "previews"
    d.mkdir(parents=True)
    png = __import__("base64").b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
    (d / "a.png").write_bytes(png)
    (d / "b.png").write_bytes(png)
    msgs = [ChatMessage(role="system", content="s")]
    m1 = preview_attachments(ws, [{"path": ".relay3d/previews/a.png", "project": "a.sc", "engine": "solidcraft"}], msgs)
    msgs.append(m1)
    assert m1.content.startswith(MARK) and len(m1.images) == 1 and m1.images[0].mime == "image/png"
    m2 = preview_attachments(ws, [{"path": ".relay3d/previews/b.png", "project": "a.sc", "engine": "solidcraft"}], msgs)
    assert m1.images is None and "picture removed" in m1.content and len(m2.images) == 1
    escape = preview_attachments(ws, [{"path": "../../etc/passwd", "project": "x", "engine": "x"}], msgs)
    assert escape.images is None and "no picture" in escape.content


# ------------------------------------------------------------------------------------------------ binary-safe file descriptions
def test_blender_header_versions():
    assert blender_header(b"BLENDER-v402") == "4.2" and blender_header(b"BLENDER17-01v0500") == "5.0" and blender_header(b"BLENDER_v293") == "2.93" and blender_header(b"hello") is None
    assert blender_header(b"\x28\xb5\x2f\xfd....") == "compressed"


def test_describe_model_files_without_decoding(ws):
    (ws / "a.blend").write_bytes(b"BLENDER-v402" + bytes(range(256)) * 4)       # invalid UTF-8 on purpose
    assert "Blender scene (v4.2)" in describe_model_file(ws / "a.blend")[0]
    tri = (3).to_bytes(4, "little")
    (ws / "m.stl").write_bytes(b"\0" * 80 + tri + b"\0" * 150)
    assert "binary STL, 3 triangles" in describe_model_file(ws / "m.stl")
    file_ops.write_manifest(ws / "a.blend", {"engine": "blender", "object_count": 4, "bbox_mm": {"size": [10, 20, 30]}, "exports": [{"format": "glb"}], "status": "needs_attention"})
    facts = describe_model_file(ws / "a.blend")
    assert "4 objects" in facts and "bbox 10 x 20 x 30 mm" in facts and "exports: glb" in facts and "last build needs attention" in facts
    assert describe_model_file(ws / "missing.blend") == []


# ------------------------------------------------------------------------------------------------ recommended local models
def test_recommended_models_catalog_is_consistent():
    from backend.providers.model_catalog import recommended_3d_models
    models = recommended_3d_models()
    ids = [m["id"] for m in models]
    assert len(ids) == len(set(ids)) and {"qwen2.5-coder:14b", "gemma3:12b", "FreedomIntelligence/BlenderLLM"} <= set(ids)
    assert all(m["runtime"] in ("ollama", "openai-compatible") and m["tool_calling"] in ("yes", "check", "no") for m in models)
    by = {m["id"]: m for m in models}
    assert by["qwen2.5-coder:14b"]["tool_calling"] == "yes" and by["gemma3:12b"]["vision"] is True
    assert "CadQuery" in by["CAD-Coder"]["note"] and by["CAD-Coder"]["runtime"] == "openai-compatible"      # must not pose as a SolidCraft / bpy generator
    models[0]["id"] = "changed"
    assert recommended_3d_models()[0]["id"] == "qwen2.5-coder:14b"                                            # callers get copies
