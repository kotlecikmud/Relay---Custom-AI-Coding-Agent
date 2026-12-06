"""3D files in the repository scanner and project detector: indexed from headers + the .3d.json sidecar, never decoded as text."""
import json
from pathlib import Path

import pytest

from backend.cad_3d_bridge import file_ops
from backend.context.project_detector import ProjectDetector
from backend.context.repo_scanner import RepoScanner
from backend.tools.filesystem import FilesystemTools
from backend.tools.ignore_rules import MODEL_FILE_EXTENSIONS, classify_file

# bytes that are not valid UTF-8 (a real .blend / binary STL / compressed container look like this)
JUNK = bytes(range(128, 256)) * 8 + b"\x00\xff\xfe"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_text("def main():\n    pass\n")
    models = tmp_path / "models"
    models.mkdir()
    (models / "vase.blend").write_bytes(b"BLENDER-v402" + JUNK)
    (models / "bracket.sc").write_bytes(b"PK\x03\x04" + JUNK)                        # not a valid zip: must not raise
    (models / "gear.stl").write_bytes(b"\0" * 80 + (2).to_bytes(4, "little") + b"\0" * 100)
    (models / "part.step").write_text("ISO-10303-21;\nHEADER;\nENDSEC;\n")
    file_ops.write_manifest(models / "bracket.sc", {"engine": "solidcraft", "object_count": 1, "bbox_mm": {"size": [60, 40, 12]},
                                                    "parameters": [{"name": "width", "value": "60 mm"}], "exports": [{"format": "stl"}]})
    (tmp_path / ".relay3d" / "previews").mkdir(parents=True)
    (tmp_path / ".relay3d" / "previews" / "x.png").write_bytes(b"\x89PNG")
    (tmp_path / ".relay3d" / "trash").mkdir()
    (tmp_path / ".relay3d" / "trash" / "old.blend").write_bytes(b"BLENDER-v300")
    return tmp_path


def test_model_extensions_are_classified_as_model_not_text():
    for ext in (".blend", ".sc", ".stl", ".step", ".glb", ".obj", ".fbx", ".3mf"):
        assert ext in MODEL_FILE_EXTENSIONS and classify_file("x" + ext) == "model"
    assert classify_file("a.py") == "source" and classify_file("a.png") is None


def test_scanner_indexes_3d_files_without_a_decode_error(repo):
    m = RepoScanner(repo).scan()
    by = {f.path: f for f in m.files}
    for p in ("models/vase.blend", "models/bracket.sc", "models/gear.stl", "models/part.step"):
        assert by[p].kind == "model" and by[p].language is None
    assert "Blender scene (v4.2)" in by["models/vase.blend"].symbols[0]
    assert "binary STL, 2 triangles" in by["models/gear.stl"].symbols
    sc = by["models/bracket.sc"].symbols
    assert "1 bodies" in sc and "bbox 60 x 40 x 12 mm" in sc and "parameters: width" in sc and "exports: stl" in sc
    assert m.source_file_count == 1                                                   # app.py only: models are not "source"


def test_scratch_folder_is_not_scanned(repo):
    paths = {f.path for f in RepoScanner(repo).scan().files}
    assert not any(p.startswith(".relay3d") for p in paths)


def test_repo_map_shows_models_with_their_facts(repo):
    text = RepoScanner(repo).scan().render()
    assert "vase.blend" in text and "bracket.sc" in text and "Blender scene" in text


def test_big_model_files_are_listed_but_not_read(repo):
    big = repo / "models" / "huge.blend"
    with open(big, "wb") as fh:
        fh.write(b"BLENDER-v402")
        fh.truncate(12 * 1024 * 1024)                                                 # sparse: far above the 1 MB source limit
    by = {f.path: f for f in RepoScanner(repo).scan().files}
    assert "models/huge.blend" in by and "12.0 MB" in by["models/huge.blend"].symbols[0]


def test_incremental_scan_reuses_unchanged_model_entries(repo):
    first = RepoScanner(repo).scan()
    second = RepoScanner(repo).scan(previous=first)
    assert {f.path: f.symbols for f in first.files} == {f.path: f.symbols for f in second.files}


def test_text_search_never_greps_model_files(repo):
    (repo / "models" / "notes.obj").write_text("# needle\nv 0 0 0\n")
    (repo / "models" / "code.py").write_text("# needle in code\n")
    res = FilesystemTools(repo).search_files("needle", is_regex=False)
    files = {r["file"].replace("\\", "/") for r in res.get("results", [])}
    assert "models/code.py" in files                                                  # the search itself works
    assert not any(f.endswith((".obj", ".blend", ".sc", ".stl")) for f in files)


def test_project_detector_lists_3d_models_and_languages(repo):
    info = ProjectDetector.inspect_directory(repo)
    assert "3D modeling (Blender)" in info["languages"] and "3D modeling (SolidCraft)" in info["languages"]
    paths = {m["path"]: m["facts"] for m in info["models_3d"]}
    assert set(paths) == {"models/vase.blend", "models/bracket.sc", "models/gear.stl", "models/part.step"}      # nothing from .relay3d
    assert any("bbox 60 x 40 x 12 mm" in f for f in paths["models/bracket.sc"])


def test_list_projects_reads_the_sidecar(repo):
    listed = {p["path"]: p for p in file_ops.list_projects(repo)}
    assert set(listed) == {"models/vase.blend", "models/bracket.sc"} and listed["models/bracket.sc"]["bbox_mm"]["size"] == [60, 40, 12]
    assert listed["models/vase.blend"]["engine"] == "blender" and listed["models/vase.blend"]["objects"] is None
