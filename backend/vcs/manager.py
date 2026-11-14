import subprocess
import threading
from pathlib import Path
from typing import Dict, Any, List, Optional
import git
from backend.security.manager import security_manager

# Repository-level write lock to prevent race conditions during concurrent operations
_repo_locks: Dict[str, threading.Lock] = {}
_repo_locks_guard = threading.Lock()

def get_repo_lock(repo_path: Path) -> threading.Lock:
    path_str = str(repo_path.resolve())
    with _repo_locks_guard:
        if path_str not in _repo_locks:
            _repo_locks[path_str] = threading.Lock()
        return _repo_locks[path_str]

class GitManager:
    @staticmethod
    def is_git_repo(path: Path) -> bool:
        try:
            _ = git.Repo(path)
            return True
        except (git.InvalidGitRepositoryError, git.NoSuchPathError):
            return False

    @staticmethod
    def init_repo(path: Path, initial_branch: str = "main") -> Dict[str, Any]:
        """git init (no-op if the folder already is a repository)."""
        if GitManager.is_git_repo(path):
            return {"status": "already_initialized", "is_git": True}
        with get_repo_lock(path):
            try:
                repo = git.Repo.init(path, initial_branch=initial_branch)
            except Exception:
                repo = git.Repo.init(path)  # older git without --initial-branch
        return {"status": "initialized", "is_git": True, "path": str(repo.working_tree_dir)}

    @staticmethod
    def get_repo(path: Path) -> git.Repo:
        return git.Repo(path)

    @staticmethod
    def get_status(path: Path) -> Dict[str, Any]:
        if not GitManager.is_git_repo(path):
            return {"is_git": False}
        repo = git.Repo(path)
        untracked = repo.untracked_files
        modified = [item.a_path for item in repo.index.diff(None)]
        staged = [item.a_path for item in repo.index.diff("HEAD")] if repo.head.is_valid() else []
        
        current_branch = None
        try:
            current_branch = repo.active_branch.name
        except TypeError:
            current_branch = "HEAD (detached)"
        except Exception:
            current_branch = "main"

        branches = [b.name for b in repo.branches]

        return {
            "is_git": True,
            "branch": current_branch,
            "branches": branches,
            "is_dirty": repo.is_dirty(untracked_files=True),
            "untracked": untracked,
            "modified": modified,
            "staged": staged,
        }

    @staticmethod
    def get_diff(path: Path, cached: bool = False) -> str:
        if not GitManager.is_git_repo(path):
            return ""
        repo = git.Repo(path)
        if cached:
            if repo.head.is_valid():
                return repo.git.diff("--cached")
            return repo.git.diff()
        return repo.git.diff()

    MAX_VERSION_BYTES = 2_000_000

    @staticmethod
    def get_file_versions(path: Path, filepath: str) -> Dict[str, Any]:
        """
        {"original": text at HEAD ("" when new/untracked), "current": text on disk ("" when deleted),
         "status": modified | untracked | deleted | unchanged, "is_git": bool, "binary": bool, "too_large": bool}.
        Line endings are normalised to \\n so a CRLF checkout does not show every line as changed.
        """
        root = Path(path).resolve()
        target = (root / filepath).resolve()
        try:
            rel = target.relative_to(root).as_posix()
        except ValueError:
            raise PermissionError("Path is outside the workspace.")

        def clean(data: bytes):
            if b"\0" in data[:8192]:
                return None
            return data.decode("utf-8", errors="replace").replace("\r\n", "\n")

        on_disk = target.is_file()
        current, binary, too_large = "", False, False
        if on_disk:
            if target.stat().st_size > GitManager.MAX_VERSION_BYTES:
                too_large = True
            else:
                text = clean(target.read_bytes())
                binary = text is None
                current = text or ""

        original, in_head = "", False
        is_git = GitManager.is_git_repo(root)
        if is_git:
            repo = git.Repo(root)
            if repo.head.is_valid():
                try:
                    blob = repo.head.commit.tree / rel
                    if blob.size <= GitManager.MAX_VERSION_BYTES:
                        text = clean(blob.data_stream.read())
                        binary = binary or text is None
                        original = text or ""
                    else:
                        too_large = True
                    in_head = True
                except KeyError:
                    in_head = False
        if not on_disk:
            status = "deleted"
        elif not in_head:
            status = "untracked"
        else:
            status = "unchanged" if original == current else "modified"
        return {
            "path": rel, "is_git": is_git, "status": status, "original": original, "current": current,
            "in_head": in_head, "exists": on_disk, "binary": binary, "too_large": too_large,
        }

    @staticmethod
    def get_log(path: Path, max_count: int = 15) -> List[Dict[str, Any]]:
        if not GitManager.is_git_repo(path):
            return []
        repo = git.Repo(path)
        if not repo.head.is_valid():
            return []
        logs = []
        for commit in repo.iter_commits(max_count=max_count):
            logs.append({
                "hexsha": commit.hexsha,
                "short_sha": commit.hexsha[:7],
                "summary": commit.summary,
                "author": commit.author.name,
                "date": commit.committed_datetime.isoformat(),
            })
        return logs

    @staticmethod
    def checkout_branch(path: Path, branch_name: str, create_new: bool = False) -> Dict[str, Any]:
        with get_repo_lock(path):
            repo = git.Repo(path)
            if create_new:
                new_branch = repo.create_head(branch_name)
                new_branch.checkout()
            else:
                repo.git.checkout(branch_name)
            return {"status": "success", "branch": branch_name}

    @staticmethod
    def commit(path: Path, message: str, author_name: Optional[str] = None, author_email: Optional[str] = None) -> Dict[str, Any]:
        with get_repo_lock(path):
            repo = git.Repo(path)
            repo.git.add(A=True)
            commit_kwargs = {}
            if author_name and author_email:
                author = git.Actor(author_name, author_email)
                commit_kwargs["author"] = author
                commit_kwargs["committer"] = author
            commit_obj = repo.index.commit(message, **commit_kwargs)
            return {"status": "success", "hexsha": commit_obj.hexsha, "short_sha": commit_obj.hexsha[:7]}

    @staticmethod
    def clone(remote_url: str, target_dir: Path, branch: Optional[str] = None, token: Optional[str] = None) -> Dict[str, Any]:
        target_dir = Path(target_dir).resolve()
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        
        url_to_use = remote_url
        if token and remote_url.startswith("https://"):
            # Inject token safely into HTTPS url
            clean_url = remote_url[len("https://"):]
            url_to_use = f"https://oauth2:{token}@{clean_url}"

        clone_kwargs = {}
        if branch:
            clone_kwargs["branch"] = branch

        with get_repo_lock(target_dir):
            repo = git.Repo.clone_from(url_to_use, str(target_dir), **clone_kwargs)
            default_b = "main"
            try:
                default_b = repo.active_branch.name
            except Exception:
                pass
            return {"status": "success", "branch": default_b, "path": str(target_dir)}

    @staticmethod
    def fetch_and_pull(path: Path, remote_name: str = "origin") -> Dict[str, Any]:
        with get_repo_lock(path):
            repo = git.Repo(path)
            if not repo.remotes:
                return {"status": "no_remotes"}
            remote = repo.remote(name=remote_name)
            fetch_info = remote.fetch()
            pull_info = remote.pull()
            return {"status": "success", "info": str(pull_info)}

    @staticmethod
    def push(path: Path, remote_name: str = "origin", branch: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
        if force:
            raise PermissionError("Force push is explicitly disabled by security policy.")
        with get_repo_lock(path):
            repo = git.Repo(path)
            if not repo.remotes:
                return {"status": "no_remotes"}
            remote = repo.remote(name=remote_name)
            target_branch = branch or (repo.active_branch.name if not repo.head.is_detached else "main")
            push_info = remote.push(refspec=f"{target_branch}:{target_branch}")
            return {"status": "success", "info": str(push_info)}

    @staticmethod
    def create_worktree(repo_path: Path, worktree_path: Path, branch_name: str) -> Dict[str, Any]:
        with get_repo_lock(repo_path):
            repo = git.Repo(repo_path)
            repo.git.worktree("add", "-b", branch_name, str(worktree_path))
            return {"status": "success", "worktree_path": str(worktree_path), "branch": branch_name}
