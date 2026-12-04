from pathlib import Path

import pytest

from backend.tools.filesystem import FilesystemTools


def test_edit_matches_indentation_differences_and_verifies_disk_write(tmp_path: Path):
    tools = FilesystemTools(tmp_path)
    tools.write_file("module.py", "def greet(name):\n    return f'Hello {name}'\n")

    result = tools.edit_file_diff(
        "module.py",
        "def greet(name):\nreturn f'Hello {name}'",
        "def greet(name):\n    return f'Hi {name}'",
    )

    assert result["status"] == "applied"
    assert result["verified"] is True
    assert result["match_mode"] == "whitespace_normalized"
    assert "Hi" in (tmp_path / "module.py").read_text(encoding="utf-8")


def test_edit_rejects_ambiguous_whitespace_normalized_match(tmp_path: Path):
    tools = FilesystemTools(tmp_path)
    tools.write_file("module.py", "def first():\n    return 1\n\ndef second():\n    return 1\n")

    with pytest.raises(ValueError, match="matches 2 locations"):
        tools.edit_file_diff("module.py", "return 1", "return 2")


def test_edit_rejects_python_syntax_regression(tmp_path: Path):
    tools = FilesystemTools(tmp_path)
    tools.write_file("module.py", "def greet():\n    return 'hello'\n")

    with pytest.raises(ValueError, match="invalid Python"):
        tools.edit_file_diff("module.py", "return 'hello'", "return 'hello'\nthis is !!!")

    assert "return 'hello'" in (tmp_path / "module.py").read_text(encoding="utf-8")
