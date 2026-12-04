import pytest
import tempfile
import os
from pathlib import Path
from backend.security.manager import SecurityManager, security_manager
from backend.tools.filesystem import FilesystemTools
from backend.vcs.manager import GitManager

def test_security_traversal_prevention():
    with tempfile.TemporaryDirectory() as tmpdir:
        workspace = Path(tmpdir) / "workspace"
        workspace.mkdir()
        
        # Valid path
        valid_path = workspace / "foo.txt"
        resolved = security_manager.validate_workspace_path(workspace, "foo.txt")
        assert resolved == valid_path.resolve()

        # Path traversal attack
        with pytest.raises(PermissionError):
            security_manager.validate_workspace_path(workspace, "../secret.txt")

def test_dpc_directory_is_editable():
    """A folder called DPC is ordinary project content, not a protected area."""
    with tempfile.TemporaryDirectory() as tmpdir:
        workspace = Path(tmpdir)
        dpc_file = security_manager.validate_workspace_path(workspace, "DPC/photo.py")
        assert dpc_file == (workspace.resolve() / "DPC" / "photo.py")

        tools = FilesystemTools(workspace)
        tools.write_file("DPC/main.py", "print('hi')\n")
        assert "hi" in tools.read_file("DPC/main.py")["content"]
        assert tools.edit_file_diff("DPC/main.py", "hi", "bye")["status"] == "applied"
        assert "bye" in tools.read_file("DPC/main.py")["content"]

        # ...and it shows up in searches/listings
        assert any("DPC" in str(x) for x in tools.search_files("bye").values() if x)

def test_command_validation():
    assert security_manager.validate_command("ls -la") is True
    assert security_manager.validate_command("npm test") is True
    assert security_manager.validate_command("rm -rf /") is False
    assert security_manager.validate_command("mkfs.ext4 /dev/sda") is False

def test_secret_encryption():
    secret = "sk-test-super-secret-key-12345"
    encrypted = security_manager.encrypt_secret(secret)
    assert encrypted != secret
    decrypted = security_manager.decrypt_secret(encrypted)
    assert decrypted == secret

def test_filesystem_tools():
    with tempfile.TemporaryDirectory() as tmpdir:
        workspace = Path(tmpdir)
        tools = FilesystemTools(workspace)

        # Write file
        res = tools.write_file("test.txt", "line1\nline2\nline3\n")
        assert res["created"] is True
        assert (workspace / "test.txt").exists()

        # Read file
        read_res = tools.read_file("test.txt")
        assert "line2" in read_res["content"]

        # Edit diff
        edit_res = tools.edit_file_diff("test.txt", "line2", "line_updated")
        assert edit_res["status"] == "applied"
        assert "line_updated" in tools.read_file("test.txt")["content"]

        # Search
        search_res = tools.search_files("line_updated")
        assert len(search_res["results"]) > 0

        # Delete
        del_res = tools.delete_file("test.txt")
        assert del_res["status"] == "deleted"
        assert not (workspace / "test.txt").exists()
