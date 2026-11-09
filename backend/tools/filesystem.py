import os
import shutil
import difflib
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional
from backend.security.manager import security_manager

IGNORED_DIRECTORIES = {
    ".git",
    "node_modules",
    "venv",
    ".venv",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".turbo",
    "coverage",
    ".pytest_cache",
    ".ruff_cache",
    "DPC",  # Strict isolation
}

class FilesystemTools:
    def __init__(self, workspace_path: Path):
        self.workspace_path = Path(workspace_path).resolve()

    def _resolve(self, path: str | Path) -> Path:
        return security_manager.validate_workspace_path(self.workspace_path, path)

    def list_dir(self, subpath: str = ".", max_depth: int = 3) -> Dict[str, Any]:
        target = self._resolve(subpath)
        if not target.exists():
            raise FileNotFoundError(f"Directory not found: {subpath}")
        if not target.is_dir():
            raise NotADirectoryError(f"Path is not a directory: {subpath}")

        def build_tree(current_path: Path, current_depth: int):
            if current_depth > max_depth:
                return []
            items = []
            try:
                for entry in sorted(os.scandir(current_path), key=lambda e: (not e.is_dir(), e.name.lower())):
                    if entry.name in IGNORED_DIRECTORIES or entry.name.startswith(".git"):
                        continue
                    rel_p = str(Path(entry.path).relative_to(self.workspace_path))
                    if entry.is_dir(follow_symlinks=False):
                        items.append({
                            "name": entry.name,
                            "path": rel_p,
                            "type": "directory",
                            "children": build_tree(Path(entry.path), current_depth + 1),
                        })
                    else:
                        items.append({
                            "name": entry.name,
                            "path": rel_p,
                            "type": "file",
                            "size": entry.stat().st_size,
                        })
            except PermissionError:
                pass
            return items

        return {
            "root": str(target.relative_to(self.workspace_path)),
            "tree": build_tree(target, 1),
        }

    def read_file(self, filepath: str, max_lines: int = 1000) -> Dict[str, Any]:
        target = self._resolve(filepath)
        if not target.exists():
            raise FileNotFoundError(f"File not found: {filepath}")
        if not target.is_file():
            raise IsADirectoryError(f"Path is a directory, not a file: {filepath}")

        with open(target, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()

        truncated = False
        if len(lines) > max_lines:
            content = "".join(lines[:max_lines])
            truncated = True
        else:
            content = "".join(lines)

        return {
            "path": str(target.relative_to(self.workspace_path)),
            "total_lines": len(lines),
            "content": content,
            "truncated": truncated,
        }

    def write_file(self, filepath: str, content: str) -> Dict[str, Any]:
        target = self._resolve(filepath)
        target.parent.mkdir(parents=True, exist_ok=True)
        
        existed = target.exists()
        old_content = ""
        if existed:
            with open(target, "r", encoding="utf-8", errors="replace") as f:
                old_content = f.read()

        with open(target, "w", encoding="utf-8") as f:
            f.write(content)

        diff = "".join(difflib.unified_diff(
            old_content.splitlines(keepends=True),
            content.splitlines(keepends=True),
            fromfile=f"a/{filepath}",
            tofile=f"b/{filepath}",
        ))

        return {
            "path": str(target.relative_to(self.workspace_path)),
            "created": not existed,
            "bytes_written": len(content.encode("utf-8")),
            "diff": diff,
        }

    def edit_file_diff(self, filepath: str, search_block: str, replace_block: str) -> Dict[str, Any]:
        target = self._resolve(filepath)
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(f"File not found: {filepath}")

        with open(target, "r", encoding="utf-8") as f:
            content = f.read()

        if search_block not in content:
            raise ValueError(f"Target search block not found in {filepath}. Please verify the exact lines to replace.")

        count = content.count(search_block)
        if count > 1:
            raise ValueError(f"Search block matches {count} locations in {filepath}. Please provide more surrounding context to match uniquely.")

        new_content = content.replace(search_block, replace_block, 1)

        diff = "".join(difflib.unified_diff(
            content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{filepath}",
            tofile=f"b/{filepath}",
        ))

        with open(target, "w", encoding="utf-8") as f:
            f.write(new_content)

        return {
            "path": str(target.relative_to(self.workspace_path)),
            "diff": diff,
            "status": "applied",
        }

    def delete_file(self, filepath: str) -> Dict[str, Any]:
        target = self._resolve(filepath)
        if not target.exists():
            raise FileNotFoundError(f"Path not found: {filepath}")

        if target.is_dir():
            shutil.rmtree(target)
            return {"path": filepath, "type": "directory", "status": "deleted"}
        else:
            target.unlink()
            return {"path": filepath, "type": "file", "status": "deleted"}

    def create_directory(self, dirpath: str) -> Dict[str, Any]:
        target = self._resolve(dirpath)
        target.mkdir(parents=True, exist_ok=True)
        return {"path": str(target.relative_to(self.workspace_path)), "status": "created"}

    def search_files(self, pattern: str, subpath: str = ".", is_regex: bool = False, max_results: int = 50) -> Dict[str, Any]:
        """
        Uses ripgrep (rg) if available, otherwise falls back to Python-based search.
        """
        target = self._resolve(subpath)
        results = []

        # Try ripgrep
        try:
            cmd = ["rg", "--json", "-m", str(max_results)]
            if not is_regex:
                cmd.append("-F")
            # Ignore patterns
            for ig in IGNORED_DIRECTORIES:
                cmd.extend(["-g", f"!{ig}/*"])
            cmd.extend([pattern, str(target)])
            
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
            if proc.returncode in [0, 1]:
                import json
                for line in proc.stdout.splitlines():
                    try:
                        data = json.loads(line)
                        if data.get("type") == "match":
                            m = data["data"]
                            file_p = str(Path(m["path"]["text"]).relative_to(self.workspace_path))
                            line_num = m["line_number"]
                            submatches = [s["match"]["text"] for s in m["submatches"]]
                            line_text = m["lines"]["text"].strip()
                            results.append({
                                "file": file_p,
                                "line": line_num,
                                "text": line_text,
                                "matches": submatches,
                            })
                            if len(results) >= max_results:
                                break
                    except Exception:
                        continue
                return {"pattern": pattern, "results": results, "engine": "ripgrep"}
        except Exception:
            pass

        # Python fallback search
        import re
        flags = 0 if is_regex else re.IGNORECASE
        compiled = re.compile(pattern if is_regex else re.escape(pattern), flags)

        for root, dirs, files in os.walk(target):
            dirs[:] = [d for d in dirs if d not in IGNORED_DIRECTORIES]
            for file in files:
                fpath = Path(root) / file
                try:
                    with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                        for idx, line in enumerate(f, start=1):
                            if compiled.search(line):
                                results.append({
                                    "file": str(fpath.relative_to(self.workspace_path)),
                                    "line": idx,
                                    "text": line.strip(),
                                })
                                if len(results) >= max_results:
                                    return {"pattern": pattern, "results": results, "engine": "python"}
                except Exception:
                    continue

        return {"pattern": pattern, "results": results, "engine": "python"}
