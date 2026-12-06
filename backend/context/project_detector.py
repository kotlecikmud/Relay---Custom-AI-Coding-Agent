import os
from pathlib import Path
from typing import Dict, Any
from backend.vcs.manager import GitManager
from backend.tools.ignore_rules import is_ignored_directory, is_ignored_filename, MODEL_FILE_EXTENSIONS
from backend.context.model_files import describe_model_file

FRAMEWORK_SIGNATURES = {
    "package.json": ("Node.js / JavaScript / TypeScript", ["npm", "react", "vue", "next", "vite", "express"]),
    "requirements.txt": ("Python", ["django", "fastapi", "flask", "pytest", "torch", "pandas"]),
    "pyproject.toml": ("Python", ["poetry", "hatch", "flit", "setuptools"]),
    "Cargo.toml": ("Rust", ["actix", "tokio", "axum"]),
    "go.mod": ("Go", ["gin", "fiber"]),
    "pom.xml": ("Java", ["spring", "maven"]),
    "build.gradle": ("Java / Kotlin", ["spring", "gradle"]),
    "composer.json": ("PHP", ["laravel", "symfony"]),
}

LANGUAGE_EXTENSIONS = {
    ".py": "Python",
    ".js": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript (React)",
    ".jsx": "JavaScript (React)",
    ".rs": "Rust",
    ".go": "Go",
    ".java": "Java",
    ".c": "C",
    ".cpp": "C++",
    ".html": "HTML",
    ".css": "CSS",
    ".sh": "Shell",
}

class ProjectDetector:
    @staticmethod
    def inspect_directory(path: Path) -> Dict[str, Any]:
        path = Path(path).resolve()
        if not path.exists() or not path.is_dir():
            raise ValueError(f"Path does not exist or is not a directory: {path}")

        languages = set()
        frameworks = set()
        instructions = []
        tests_found = []
        entry_points = []
        models_3d = []

        # Check for AGENTS.md, README.md, etc.
        for doc in ["AGENTS.md", "README.md", "CONTRIBUTING.md"]:
            doc_path = path / doc
            if doc_path.is_file():
                try:
                    with open(doc_path, "r", encoding="utf-8", errors="ignore") as f:
                        instructions.append({"file": doc, "content": f.read(4000)})
                except Exception:
                    pass

        # Inspect root files and one level down
        for root, dirs, files in os.walk(path):
            # Exclude node_modules, .git, venv and other non-source directories
            dirs[:] = [d for d in dirs if not is_ignored_directory(d, Path(root))]
            files = [f for f in files if not is_ignored_filename(f)]
            
            for file in files:
                ext = Path(file).suffix
                if ext in LANGUAGE_EXTENSIONS:
                    languages.add(LANGUAGE_EXTENSIONS[ext])

                # 3D / CAD files: described from the header and the .3d.json sidecar, never decoded as text
                if ext.lower() in (".blend", ".sc"):
                    languages.add("3D modeling (Blender)" if ext.lower() == ".blend" else "3D modeling (SolidCraft)")
                if ext.lower() in MODEL_FILE_EXTENSIONS and len(models_3d) < 30:
                    models_3d.append({"path": str((Path(root) / file).relative_to(path)).replace(os.sep, "/"),
                                      "facts": describe_model_file(Path(root) / file)})

                # Check framework files
                if file in FRAMEWORK_SIGNATURES:
                    fw_name, keywords = FRAMEWORK_SIGNATURES[file]
                    frameworks.add(fw_name)
                    # Read file to detect specific framework packages
                    try:
                        filepath = Path(root) / file
                        with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                            content = f.read().lower()
                            for kw in keywords:
                                if kw in content:
                                    frameworks.add(kw.capitalize())
                    except Exception:
                        pass

                # Detect entry points
                if file in ["main.py", "app.py", "index.ts", "index.js", "src/main.ts", "src/main.tsx", "main.go", "src/main.rs"]:
                    entry_points.append(str((Path(root) / file).relative_to(path)))

                # Detect test files
                if "test" in file.lower() or file.endswith(("_test.go", ".spec.ts", ".spec.js", ".test.tsx", ".test.ts")):
                    tests_found.append(str((Path(root) / file).relative_to(path)))

        git_status = GitManager.get_status(path)

        return {
            "name": path.name,
            "path": str(path),
            "is_git": git_status.get("is_git", False),
            "branch": git_status.get("branch"),
            "is_dirty": git_status.get("is_dirty", False),
            "languages": sorted(list(languages)),
            "frameworks": sorted(list(frameworks)),
            "entry_points": entry_points[:10],
            "tests_found": tests_found[:20],
            "models_3d": models_3d,
            "instructions": instructions,
        }
