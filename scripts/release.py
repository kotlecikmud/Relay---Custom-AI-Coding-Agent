#!/usr/bin/env python3
"""Developer-side release tooling (used by upload.bat and by the GitHub Actions workflow).

    python scripts/release.py show                       print the current version
    python scripts/release.py note --type fixed --en "..." [--pl "..."]
                                                         queue a changelog line for the next release
    python scripts/release.py bump patch|minor|major     start a release: VERSION, pyproject.toml, frontend/package.json,
                                                         CHANGELOG.json (queued notes -> new entry) and CHANGELOG.md
    python scripts/release.py interactive                what upload.bat runs: asks whether this push is a release
    python scripts/release.py validate                   CI: versions agree, changelog is well-formed
    python scripts/release.py notes [--lang en|pl]       release notes of the current version (markdown)
    python scripts/release.py build-release --out DIR --source-sha SHA
                                                         CI: assemble the tree for the `release` branch + update-manifest.json

Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, ROOT.as_posix())

from backend.updater import changelog as cl  # noqa: E402
from backend.updater import manifest as mf  # noqa: E402
from backend.updater import version as ver  # noqa: E402

# Files that exist only for developers and are NOT shipped to the `release` branch.
DEV_ONLY_PREFIXES = (".github/",)
DEV_ONLY_FILES = ("upload.bat",)


def write_lf(path: Path, text: str) -> None:
    """Always LF: on Windows Path.write_text would turn LF into CRLF, which breaks tag names / hashes in CI."""
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def die(msg: str, code: int = 1):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(code)


# ------------------------------------------------------------------------------------ version files
def write_version_files(new: str) -> None:
    write_lf(ROOT / "VERSION", new + "\n")
    pp = ROOT / "pyproject.toml"
    if pp.is_file():
        text = pp.read_text(encoding="utf-8")
        write_lf(pp, re.sub(r'(?m)^version\s*=\s*"[^"]*"', f'version = "{new}"', text, count=1))
    pj = ROOT / "frontend" / "package.json"
    if pj.is_file():
        text = pj.read_text(encoding="utf-8")
        write_lf(pj, re.sub(r'("version"\s*:\s*)"[^"]*"', rf'\g<1>"{new}"', text, count=1))


def read_declared_versions() -> dict:
    out = {"VERSION": ver.read_version(ROOT)}
    pp = ROOT / "pyproject.toml"
    if pp.is_file():
        m = re.search(r'(?m)^version\s*=\s*"([^"]*)"', pp.read_text(encoding="utf-8"))
        out["pyproject.toml"] = m.group(1) if m else ""
    pj = ROOT / "frontend" / "package.json"
    if pj.is_file():
        out["frontend/package.json"] = json.loads(pj.read_text(encoding="utf-8")).get("version", "")
    return out


# ------------------------------------------------------------------------------------ commands
def cmd_show(_a):
    print(ver.read_version(ROOT))


def cmd_note(a):
    data = cl.load(ROOT)
    item = {"type": a.type, "en": a.en.strip()}
    if a.pl:
        item["pl"] = a.pl.strip()
    data["unreleased"].append(item)
    cl.save(data, ROOT)
    print(f"queued ({len(data['unreleased'])} pending note(s))")


def do_bump(kind: str, title_en: str = "", title_pl: str = "") -> str:
    data = cl.load(ROOT)
    if not data["unreleased"]:
        die("There are no queued changelog notes. Add some first (release.py note ...) or use `interactive`.")
    current = ver.read_version(ROOT)
    new = ver.bump(current, kind)
    entry = {"version": new, "date": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
    if title_en:
        entry["title"] = {"en": title_en, **({"pl": title_pl} if title_pl else {})}
    entry["changes"] = data["unreleased"]
    data["entries"].insert(0, entry)
    data["unreleased"] = []
    problems = cl.validate(data)
    if problems:
        die("Changelog is invalid:\n  - " + "\n  - ".join(problems))
    cl.save(data, ROOT)
    write_lf(ROOT / "CHANGELOG.md", cl.render_markdown(data))
    write_version_files(new)
    print(f"Version {current} -> {new}")
    return new


def cmd_bump(a):
    do_bump(a.kind, a.title_en or "", a.title_pl or "")


def ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def cmd_interactive(_a):
    current = ver.read_version(ROOT)
    data = cl.load(ROOT)
    print(f"\nCurrent version: {current}")
    if data["unreleased"]:
        print(f"{len(data['unreleased'])} queued changelog note(s) will be included.")
    print("\nIs this push a RELEASE for users?  (users get it automatically through the update system)")
    print("  n = no, just upload to the dev branch      p = patch (bug fixes)")
    print("  m = minor (new features)                   M = MAJOR (breaking changes)")
    choice = ask("Choice [n]: ")
    kind = {"p": "patch", "m": "minor", "M": "major"}.get(choice)
    if not kind:
        print("Not a release - only the dev branch will be updated.")
        return
    print("\nDescribe what changed. One line per change; finish with an empty line.")
    print("Types: a=added  c=changed  f=fixed  r=removed  s=security")
    types = {"a": "added", "c": "changed", "f": "fixed", "r": "removed", "s": "security"}
    while True:
        t = ask("\nType (a/c/f/r/s, Enter = done): ").lower()
        if not t:
            if cl.load(ROOT)["unreleased"]:
                break
            print("  At least one change is required for a release.")
            continue
        if t not in types:
            print("  Unknown type.")
            continue
        en = ask("  English : ")
        if not en:
            print("  English text is required.")
            continue
        pl = ask("  Polski  : ")
        item = {"type": types[t], "en": en}
        if pl:
            item["pl"] = pl
        data = cl.load(ROOT)
        data["unreleased"].append(item)
        cl.save(data, ROOT)
    title_en = ask("\nOptional headline in English (Enter = none): ")
    title_pl = ask("Optional headline in Polish  (Enter = none): ") if title_en else ""
    do_bump(kind, title_en, title_pl)


def cmd_validate(_a):
    problems = []
    versions = read_declared_versions()
    if len(set(versions.values())) != 1:
        problems.append(f"version files disagree: {versions}")
    cur = versions["VERSION"]
    if not ver.is_valid(cur) or cur == "0.0.0":
        problems.append(f"VERSION is not a valid version: {cur!r}")
    problems += cl.validate(cl.load(ROOT), cur)
    md = ROOT / "CHANGELOG.md"
    if md.is_file() and md.read_text(encoding="utf-8") != cl.render_markdown(cl.load(ROOT)):
        problems.append("CHANGELOG.md is out of date (run: python scripts/release.py render)")
    if problems:
        die("\n  - ".join(["validation failed:"] + problems))
    print(f"OK - version {cur}")


def cmd_render(_a):
    write_lf(ROOT / "CHANGELOG.md", cl.render_markdown(cl.load(ROOT)))
    print("CHANGELOG.md written")


def cmd_notes(a):
    cur = ver.read_version(ROOT)
    entry = cl.entry_for(cl.load(ROOT), cur)
    if not entry:
        die(f"No changelog entry for {cur}")
    lang = a.lang
    heads = {"added": ("Added", "Dodano"), "changed": ("Changed", "Zmieniono"), "fixed": ("Fixed", "Naprawiono"),
             "removed": ("Removed", "Usunięto"), "security": ("Security", "Bezpieczeństwo")}
    out = []
    title = (entry.get("title") or {})
    if title.get(lang) or title.get("en"):
        out += [f"**{title.get(lang) or title['en']}**", ""]
    for t in cl.CHANGE_TYPES:
        items = [c for c in entry["changes"] if c["type"] == t]
        if items:
            out += [f"### {heads[t][1 if lang == 'pl' else 0]}"] + [f"- {c.get(lang) or c['en']}" for c in items] + [""]
    sys.stdout.buffer.write(("\n".join(out).rstrip() + "\n").encode("utf-8"))


def git_bytes(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=str(ROOT), check=True, capture_output=True).stdout


def cmd_build_release(a):
    out = Path(a.out).resolve()
    if out.exists() and any(out.iterdir()):
        die(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    listed = git_bytes("ls-files", "-z", "--cached").split(b"\0")
    files = {}
    for raw in listed:
        if not raw:
            continue
        path = raw.decode("utf-8")
        if path.startswith(DEV_ONLY_PREFIXES) or path in DEV_ONLY_FILES:
            continue
        # Read the committed blob (not the working tree) so no line-ending filter can alter the bytes.
        files[path] = git_bytes("show", f"HEAD:{path}")
    version = ver.read_version(ROOT)
    manifest = mf.build_manifest(files, version, a.source_sha, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    for path, content in files.items():
        dest = out / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
    write_lf(out / mf.MANIFEST_NAME, json.dumps(manifest, indent=2) + "\n")
    print(f"release tree for {version}: {len(files)} files + {mf.MANIFEST_NAME} -> {out}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show").set_defaults(fn=cmd_show)
    p = sub.add_parser("note")
    p.add_argument("--type", choices=cl.CHANGE_TYPES, required=True)
    p.add_argument("--en", required=True)
    p.add_argument("--pl", default="")
    p.set_defaults(fn=cmd_note)
    p = sub.add_parser("bump")
    p.add_argument("kind", choices=("patch", "minor", "major"))
    p.add_argument("--title-en", default="")
    p.add_argument("--title-pl", default="")
    p.set_defaults(fn=cmd_bump)
    sub.add_parser("interactive").set_defaults(fn=cmd_interactive)
    sub.add_parser("validate").set_defaults(fn=cmd_validate)
    sub.add_parser("render").set_defaults(fn=cmd_render)
    p = sub.add_parser("notes")
    p.add_argument("--lang", choices=("en", "pl"), default="en")
    p.set_defaults(fn=cmd_notes)
    p = sub.add_parser("build-release")
    p.add_argument("--out", required=True)
    p.add_argument("--source-sha", required=True)
    p.set_defaults(fn=cmd_build_release)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
