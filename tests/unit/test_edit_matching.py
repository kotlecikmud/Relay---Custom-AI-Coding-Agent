from pathlib import Path

import pytest

from backend.tools.filesystem import FilesystemTools


def test_crlf_file_with_lf_search_keeps_crlf(tmp_path: Path):
    (tmp_path / "a.txt").write_bytes(b"alpha\r\nbeta\r\ngamma\r\n")
    r = FilesystemTools(tmp_path).edit_file_diff("a.txt", "beta\ngamma", "beta\nGAMMA\nextra")
    assert r["status"] == "applied"
    assert (tmp_path / "a.txt").read_bytes() == b"alpha\r\nbeta\r\nGAMMA\r\nextra\r\n"


def test_shifted_indentation_is_reapplied_to_the_replacement(tmp_path: Path):
    t = FilesystemTools(tmp_path)
    t.write_file("ind.py", "class A:\n    def f(self):\n        x = 1\n        return x\n")
    t.edit_file_diff("ind.py", "def f(self):\n    x = 1\n    return x", "def f(self):\n    x = 2\n    return x")
    assert (tmp_path / "ind.py").read_text() == "class A:\n    def f(self):\n        x = 2\n        return x\n"


def test_typo_level_difference_is_applied_but_a_different_block_is_not(tmp_path: Path):
    t = FilesystemTools(tmp_path)
    t.write_file("fz.txt", "\n".join(f"line number {i} does something useful here" for i in range(40)) + "\n")
    r = t.edit_file_diff(
        "fz.txt",
        "line number 10 does something useful here\nline number 11 does something usefull here\nline number 12 does something useful here",
        "REPLACED",
    )
    assert r["match_mode"].startswith("fuzzy_")
    with pytest.raises(ValueError, match="closest text in the file"):
        t.edit_file_diff("fz.txt", "line number 20 does something else entirely\nline number 21 does something useful here", "x")


def test_missing_arguments_are_reported_by_name():
    from backend.agent.tool_executor import ToolExecutor
    with pytest.raises(ValueError, match="without: filepath"):
        ToolExecutor.validate_args("edit_file", {"search_block": "a", "replace_block": "b"})
