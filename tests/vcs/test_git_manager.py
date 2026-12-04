import pytest
import tempfile
import git
from pathlib import Path
from backend.vcs.manager import GitManager

def test_git_manager_lifecycle():
    with tempfile.TemporaryDirectory() as tmpdir:
        repo_dir = Path(tmpdir) / "repo"
        repo_dir.mkdir()

        # Initialize git repo
        repo = git.Repo.init(repo_dir)
        test_file = repo_dir / "README.md"
        test_file.write_text("# Test Repo")

        status = GitManager.get_status(repo_dir)
        assert status["is_git"] is True
        assert "README.md" in status["untracked"]

        # Commit
        res = GitManager.commit(repo_dir, "Initial commit", author_name="Tester", author_email="tester@example.com")
        assert res["status"] == "success"

        # Check status after commit
        status_after = GitManager.get_status(repo_dir)
        assert len(status_after["untracked"]) == 0

        # Branch
        branch_res = GitManager.checkout_branch(repo_dir, "feature-1", create_new=True)
        assert branch_res["status"] == "success"
        assert GitManager.get_status(repo_dir)["branch"] == "feature-1"

        # Log
        logs = GitManager.get_log(repo_dir)
        assert len(logs) == 1
        assert logs[0]["summary"] == "Initial commit"
