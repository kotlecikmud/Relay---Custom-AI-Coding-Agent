"""
Advanced mode (formerly "Reverse engineering").

A framework for large, document-driven work: analysing binaries (Ghidra, REA), analysing existing source code, or building an
extensive project from its documentation. Workflow (runs before the normal agent loop, once per session or on /replan):

  1. collect the documentation: the TXT / MD / PDF files dropped onto the chat (their text is stored with the message - the
     repository is NOT searched for documentation), and the binaries / source tree that are in the workspace
  2. read the documentation - in ONE model call when it fits the model's context (preferred), otherwise in chunks:
        chunk -> compact notes -> (merge notes if still too big) -> one planning call
  3. the model produces a Digest (what to remember from the documents) and a numbered Plan that fits the kind of work
  4. Supervised: the user reviews / edits / comments / approves the plan (comments -> the model revises it -> review again)
     Autonomous: the plan is displayed and execution starts right away
  5. the agent loop then works through the approved plan with the workspace tools (+ Ghidra / REA when enabled); progress is
     tracked per step and durable findings are stored so they survive context compaction. The dropped documents stay readable
     through the read_document tool.

The controller never talks to a provider directly: it gets an `llm(messages) -> str` callback from the agent loop (which owns
key routing, hand-off and usage accounting).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from backend.config.settings import settings
from backend.ghidra_bridge.tools import BINARY_EXTENSIONS
from backend.providers.base import ChatMessage

MAX_DOCS = 16
MAX_DOC_CHARS = 3_000_000
MAX_BINARIES_LISTED = 80
MAX_DIGEST_CHARS = 9000
MAX_REVISIONS = 12
SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__", "dist", "build", ".idea", ".vscode", "analysis", "data"}

PLANNER_SYSTEM = """You are the lead of an extensive, document-driven software project. A coding agent with a Python / any-language workspace{tools_sentence} will carry out your plan. Depending on the objective the work is one of: (A) BUILD a project from its documentation (specification, requirements, API docs, design notes), (B) ANALYSE existing source code or binaries and document / port / improve them, or (C) a mix of both.

Read the documentation and the objective, then output EXACTLY two markdown sections and nothing else:

## Digest
A compact, factual digest of the documents that the agent must keep in mind for the whole project: goals, scope, requirements (numbered if the documents number them), architecture, modules, data models, APIs, protocols, message/packet formats, names, constants and values, technology constraints, acceptance criteria, open questions. Prefer exact identifiers and numbers over prose. At most 1200 words.

## Plan
A numbered plan, each step on its own line in the form:
N. **Short title** - what to do, in which files / modules / with which tools. Deliverable: the file or finding it produces.

Rules for the plan:
- Size it to the project: 8 to 14 steps for a small one, up to 40 for a large one. Every step must be completable in one working session and verifiable.
{rules}- Break build work into milestones: project skeleton and tooling -> core data model / interfaces -> one step per module or feature area -> integration -> tests -> documentation -> final review against the requirements.
- Map every requirement of the documents to at least one step; put the requirement numbers / section names into the step text so progress can be checked.
- Include test steps (unit tests per module, an integration or end-to-end test) and a final review / summary step.
- Be concrete about the objective; do not invent facts the documents do not contain; list contradictions and unknowns as open questions in the digest. Do not perform any step yourself."""

TOOLS_SENTENCE_GHIDRA = " and Ghidra (decompiler, disassembler, cross-references, strings, imports/exports, call graphs, data types, scripting)"
RULES_BINARIES = "- Binaries are present in the workspace: step 1 imports and triages them (formats, imports/exports, strings, size-sorted functions); use terms from the documents as search seeds (strings, imported API names, constants, struct names) to locate the relevant code; write findings to analysis/*.md.\n"
RULES_SOURCE = "- If the workspace already holds source code, begin with a step that maps it (structure, entry points, dependencies) and plan changes as extensions of what exists rather than a rewrite.\n"

CHUNK_PROMPT = """You are reading part {i} of {n} of the project documentation for a large software project.

Objective: {objective}

Extract ONLY what is useful for that objective, as compact bullet notes: requirements, components / architecture, data models, APIs, protocols and message or packet formats, command / API names, constants and values, file and binary names, state machines, constraints, acceptance criteria, open questions. Keep exact identifiers and numbers. No filler, at most 600 words.

--- DOCUMENT PART {i}/{n} ---
{text}"""

MERGE_PROMPT = """Merge these partial notes from a project's documentation into one deduplicated set of compact bullet notes (at most {words} words). Keep every exact identifier, number, name and open question; drop repetition.

{text}"""

REVISE_PROMPT = """The user reviewed the plan and wants changes.

Current plan:
{plan}

User comments:
{comments}

Output the revised plan as a single section starting with the line '## Plan', using the same numbered format. Keep steps the user did not comment on unless a change requires adjusting them."""

ADVANCED_DIRECTIVE = """## Advanced mode
You are carrying out a large, document-driven project guided by the dropped documents and an approved plan. The work may be building a project from its specification, analysing source code, or researching binaries.
Method:
- Work through the plan in order. Mark progress with update_plan_step (in_progress when you start a step, completed with a one-line result when done).
- The documents the user dropped stay available: read_document(name, start, length) reads any part of them, list_documents shows them. Re-read the relevant section before implementing it; never rely on memory of a long document.
- Save every durable fact or decision with record_finding (requirements, interface contracts, naming conventions, packet layouts, struct fields, open questions) - old messages get dropped, findings do not.
- Build incrementally: after each module run its tests (run_terminal) and fix failures before moving on. Keep the code consistent with the architecture you wrote down (docs/ARCHITECTURE.md, or analysis/ARCHITECTURE.md for analysis projects).
- Distinguish what is VERIFIED (read in the code / binary, or confirmed by a passing test) from what is only stated in the documents; flag contradictions and unknowns explicitly. Never invent requirements, byte layouts or constants.
- Be economical: read the code that matters, not everything."""

ADVANCED_BINARY_DIRECTIVE = """
Binary analysis (Ghidra):
- Import and analyze binaries with ghidra_import first. list_dir/find_files hide binaries; pass the folder or a glob to ghidra_import.
- Start from documentation terms: ghidra_strings, ghidra_externals (imports), ghidra_search_bytes, ghidra_symbols; then ghidra_xrefs / ghidra_callgraph to reach the code, ghidra_decompile to read it.
- Improve the Ghidra database as you learn: ghidra_rename, ghidra_set_signature, ghidra_set_type / ghidra_datatypes (structs), ghidra_comment. Decompile again after renaming to see the effect.
- For broad searches over many functions use ghidra_export, then search_files / read_file on analysis/ghidra/<program>/decompiled. Use ghidra_run_script for anything the other tools cannot do.
- Write results to analysis/NOTES.md (running log), analysis/PROTOCOL.md (message formats, sequences, state machine), analysis/ARCHITECTURE.md (the target design). When the plan reaches the design steps, also create the code skeleton and tests the plan calls for."""


# ------------------------------------------------------------------------------------------------ discovery
def _is_skipped(path: Path, root: Path) -> bool:
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        return True
    return any(p in SKIP_DIRS or p.startswith(".") for p in rel_parts[:-1])


def discover_inputs(workspace: Path, documents: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The dropped documents (name + size) and the candidate binaries of the workspace.

    Documentation is NEVER searched for in the repository: it is whatever the user dropped onto the chat (TXT / MD / PDF).
    """
    root = Path(workspace).resolve()
    docs: List[Dict[str, Any]] = []
    seen = set()
    for d in documents:
        name = str(d.get("name") or "").strip()
        if name and name not in seen:
            seen.add(name)
            docs.append({"name": name, "chars": len(d.get("text") or "")})
    binaries: List[Tuple[str, int]] = []
    for dirpath, dirnames, files in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for f in sorted(files):
            fp = Path(dirpath) / f
            if fp.suffix.lower() in BINARY_EXTENSIONS:
                try:
                    binaries.append((str(fp.relative_to(root)).replace("\\", "/"), fp.stat().st_size))
                except OSError:
                    pass
        if len(binaries) > 500:
            break
    return {
        "docs": [d["name"] for d in docs[:MAX_DOCS]],
        "doc_sizes": docs[:MAX_DOCS],
        "binaries": [f"{n} ({s // 1024} KB)" for n, s in binaries[:MAX_BINARIES_LISTED]],
        "binary_count": len(binaries),
    }


def find_document(documents: List[Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    """Exact name first, then case-insensitive, then a unique substring."""
    name = (name or "").strip()
    for d in documents:
        if d.get("name") == name:
            return d
    low = name.lower()
    for d in documents:
        if str(d.get("name", "")).lower() == low:
            return d
    hits = [d for d in documents if low and low in str(d.get("name", "")).lower()]
    return hits[0] if len(hits) == 1 else None


def read_document_tool(docs: List[Dict[str, Any]], args: Dict[str, Any]) -> Dict[str, Any]:
    if not docs:
        raise ValueError("No documents were dropped onto this chat.")
    name = str(args.get("name") or "").strip()
    doc = find_document(docs, name) if name else (docs[0] if len(docs) == 1 else None)
    if doc is None:
        raise ValueError("Unknown document '%s'. Available: %s" % (name, ", ".join(d["name"] for d in docs)))
    text = doc.get("text") or ""
    try:
        start = max(0, int(args.get("start") or 0))
        length = max(500, min(int(args.get("length") or 12000), 40000))
    except (TypeError, ValueError):
        raise ValueError("start and length must be integers")
    part = text[start:start + length]
    return {"name": doc["name"], "total_chars": len(text), "start": start, "end": start + len(part),
            "more": start + len(part) < len(text), "text": part}


def list_documents_tool(docs: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"documents": [{"name": d["name"], "chars": len(d.get("text") or ""), "kind": d.get("kind")} for d in docs]}


# ------------------------------------------------------------------------------------------------ budget / chunking
def context_budget_chars(provider_name: Optional[str], model: Optional[str]) -> int:
    """How many characters of documentation one request may safely carry (leaves room for prompt + answer)."""
    p = (provider_name or "").lower()
    m = (model or "").lower()
    if p in ("ollama", "local_qwen"):
        return max(6000, int(settings.ollama_num_ctx * 3 * 0.45))
    if p in ("lmstudio", "vllm"):
        return 24_000
    if p == "groq":
        return 14_000            # free tiers allow only ~6-8k tokens per request
    if p == "gemini":
        return 400_000
    if p == "anthropic":
        return 300_000
    if p == "openai":
        return 90_000 if ("mini" in m or "3.5" in m) else 200_000
    return 60_000


def chunk_markdown(text: str, max_chars: int) -> List[str]:
    """Split on markdown headings (then paragraphs, then hard) into pieces of at most max_chars."""
    max_chars = max(2000, max_chars)
    if len(text) <= max_chars:
        return [text]
    sections = re.split(r"(?m)^(?=#{1,4}\s)", text)
    pieces: List[str] = []
    for sec in sections:
        if len(sec) <= max_chars:
            pieces.append(sec)
            continue
        buf = ""
        for para in re.split(r"\n\s*\n", sec):
            if len(para) > max_chars:                  # a single huge paragraph / code block: cut hard
                if buf:
                    pieces.append(buf)
                    buf = ""
                pieces += [para[i:i + max_chars] for i in range(0, len(para), max_chars)]
            elif len(buf) + len(para) + 2 > max_chars:
                pieces.append(buf)
                buf = para
            else:
                buf = f"{buf}\n\n{para}" if buf else para
        if buf:
            pieces.append(buf)
    merged: List[str] = []
    for p in pieces:                                   # re-join small neighbours so we do not make a call per heading
        if merged and len(merged[-1]) + len(p) <= max_chars:
            merged[-1] += p
        else:
            merged.append(p)
    return [m for m in merged if m.strip()]


# ------------------------------------------------------------------------------------------------ plan parsing
def _split_title(text: str) -> Tuple[str, str]:
    m = re.match(r"^\*\*(.+?)\*\*\s*[-:\u2013\u2014]*\s*(.*)$", text, re.DOTALL)
    if m:
        return m.group(1).strip(" *_:"), m.group(2).strip()
    m = re.match(r"^(.{3,90}?)\s+[-\u2013\u2014:]\s+(.*)$", text, re.DOTALL)
    if m:
        return m.group(1).strip(" *_"), m.group(2).strip()
    return text.strip(" *_"), ""


def parse_plan_steps(plan_text: str) -> List[Dict[str, str]]:
    steps: List[Dict[str, str]] = []
    cur: Optional[List[str]] = None
    for line in (plan_text or "").splitlines():
        m = re.match(r"^\s*(\d{1,2})[.)]\s+(.*\S)\s*$", line)
        if m:
            if cur is not None:
                steps.append(cur)
            cur = [m.group(2)]
        elif cur is not None and line.strip() and not re.match(r"^\s*#{1,6}\s", line):
            cur.append(line.strip().lstrip("-*\u2022 "))
        elif cur is not None and re.match(r"^\s*#{1,6}\s", line):
            break
    if cur is not None:
        steps.append(cur)
    out = []
    for parts in steps:
        title, details = _split_title(" ".join(parts))
        out.append({"title": title[:160], "details": details[:900]})
    return out


def parse_planner_output(text: str) -> Tuple[str, List[Dict[str, str]]]:
    """(digest, steps). Tolerates a missing Digest header; steps are empty if no numbered list was found."""
    text = text or ""
    plan_m = re.search(r"(?im)^\s*#{1,4}\s*plan\b.*$", text)
    dig_m = re.search(r"(?im)^\s*#{1,4}\s*digest\b.*$", text)
    plan_text = text[plan_m.end():] if plan_m else text
    digest = ""
    if dig_m:
        end = plan_m.start() if plan_m and plan_m.start() > dig_m.end() else len(text)
        digest = text[dig_m.end():end].strip()
    return digest[:MAX_DIGEST_CHARS], parse_plan_steps(plan_text)


def step_description(step: Dict[str, str]) -> str:
    return step["title"] + (f" - {step['details']}" if step.get("details") else "")


def fallback_plan(binaries: bool = False) -> List[Dict[str, str]]:
    """Used only if the model cannot produce a parseable plan twice, so the workflow never dead-ends."""
    items = [
        ("Digest the documents and map the workspace", "Read every dropped document (read_document), list requirements and open questions, survey the existing files. Deliverable: docs/REQUIREMENTS.md."),
    ]
    if binaries:
        items.append(("Import and triage the binaries", "ghidra_import, ghidra_program_info, ghidra_externals, ghidra_strings, ghidra_functions sort=size. Deliverable: analysis/NOTES.md overview."))
        items.append(("Map documentation terms to code", "Search strings, imports and constants taken from the documents; follow xrefs to the relevant functions."))
    items += [
        ("Design the architecture", "Modules, interfaces, data model, error handling, test strategy. Deliverable: docs/ARCHITECTURE.md."),
        ("Create the project skeleton and tooling", "Package layout, dependency file, test runner, lint config."),
        ("Implement the core data model and interfaces", "The shared types and contracts every module uses, with unit tests."),
        ("Implement the feature modules", "One module at a time in the order of the architecture; run its tests after each."),
        ("Integrate and test end to end", "Wire the modules together; add an integration test of the main scenario."),
        ("Write the documentation", "README with setup, usage and the mapping of requirements to modules."),
        ("Review against the requirements", "Check every requirement; list verified facts, gaps, open questions and next steps."),
    ]
    return [{"title": t, "details": d} for t, d in items]


def plan_markdown(steps: List[Dict[str, str]], revision: int = 0) -> str:
    head = "**Advanced plan**" + (f" (revision {revision})" if revision else "")
    return head + "\n\n" + "\n".join(f"{i}. **{s['title']}**" + (f" - {s['details']}" if s.get("details") else "") for i, s in enumerate(steps, 1))


# ------------------------------------------------------------------------------------------------ controller
LLM = Callable[[List[ChatMessage]], Awaitable[str]]


class PlanCancelled(Exception):
    pass


@dataclass
class PlanDecision:
    decision: str                       # approved | revise | cancelled
    comments: str = ""
    steps: Optional[List[str]] = None   # user-edited step texts


class AdvancedController:
    def __init__(self, *, session, task, workspace: Path, llm: LLM, budget_chars: Callable[[], int],
                 supervised: bool, save_state: Callable[[Dict[str, Any]], None], post_message: Callable[[str], Awaitable[None]],
                 emit: Callable[[str, Dict[str, Any]], Awaitable[None]], progress: Callable[[str, str], Awaitable[None]],
                 wait_decision: Callable[[], Awaitable[PlanDecision]], set_status: Callable[[str], Awaitable[None]],
                 record_steps: Callable[[List[str]], Awaitable[None]],
                 documents: Callable[[], List[Dict[str, Any]]] = lambda: [], ghidra_enabled: bool = False):
        self.session, self.task, self.workspace = session, task, Path(workspace)
        self.documents, self.ghidra_enabled = documents, ghidra_enabled
        self.llm, self.budget_chars = llm, budget_chars
        self.supervised = supervised
        self.save_state, self.post_message, self.emit, self.progress = save_state, post_message, emit, progress
        self.wait_decision, self.set_status, self.record_steps = wait_decision, set_status, record_steps
        self.state: Dict[str, Any] = dict(session.re_state or {})

    # ---- state
    def persist(self) -> None:
        self.save_state(dict(self.state))

    @property
    def active_plan(self) -> List[Dict[str, Any]]:
        return self.state.get("plan") or []

    def needs_planning(self, found: Dict[str, Any]) -> bool:
        if not self.state.get("plan_approved"):
            return True
        if "/replan" in (self.task.prompt or "").lower():
            return True
        # a document dropped after the plan was approved is new input: plan again so it is taken into account
        known = set(self.state.get("docs") or [])
        return bool(found["docs"]) and not set(found["docs"]) <= known

    # ---- document tools (the agent reads the dropped documents through these)
    async def read_document(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return read_document_tool(self.documents(), args)

    async def list_documents(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return list_documents_tool(self.documents())

    # ---- reading the documentation
    def _read_docs(self, names: List[str]) -> List[Tuple[str, str]]:
        by_name = {d["name"]: d for d in self.documents()}
        out = []
        for name in names:
            d = by_name.get(name)
            if not d:
                continue
            text = d.get("text") or ""
            if len(text) > MAX_DOC_CHARS:
                text = text[:MAX_DOC_CHARS] + "\n[... document truncated ...]"
            out.append((name, text))
        return out

    async def _condense(self, objective: str, docs: List[Tuple[str, str]], budget: int) -> str:
        """Chunked reading: notes per chunk, merged (repeatedly if needed) until they fit the budget."""
        pieces: List[str] = []
        for rel, text in docs:
            for part in chunk_markdown(text, max(4000, budget - 4000)):
                pieces.append(f"[{rel}]\n{part}")
        notes: List[str] = []
        for i, piece in enumerate(pieces, 1):
            await self.progress("planning", f"Reading documentation: part {i}/{len(pieces)}...")
            notes.append(await self.llm([
                ChatMessage(role="system", content="You extract compact, exact notes from technical documentation."),
                ChatMessage(role="user", content=CHUNK_PROMPT.format(i=i, n=len(pieces), objective=objective, text=piece)),
            ]))
        merged = "\n\n".join(notes)
        rounds = 0
        while len(merged) > int(budget * 0.6) and rounds < 3 and len(notes) > 1:
            rounds += 1
            await self.progress("planning", f"Condensing documentation notes (round {rounds})...")
            groups = chunk_markdown(merged, max(4000, int(budget * 0.5)))
            notes = [await self.llm([ChatMessage(role="user", content=MERGE_PROMPT.format(words=500, text=g))]) for g in groups]
            merged = "\n\n".join(notes)
        return merged

    def _planner_system(self, inputs: Dict[str, Any]) -> str:
        rules = ""
        if inputs["binary_count"]:
            rules += RULES_BINARIES
        rules += RULES_SOURCE
        return PLANNER_SYSTEM.format(tools_sentence=TOOLS_SENTENCE_GHIDRA if self.ghidra_enabled else "", rules=rules)

    async def _plan_call(self, objective: str, material: str, material_kind: str, inputs: Dict[str, Any], extra: str = "") -> str:
        bins = "\n".join(f"- {b}" for b in inputs["binaries"]) or "(none)"
        user = (
            f"# Objective\n{objective}\n\n# Binaries in the workspace ({inputs['binary_count']})\n{bins}\n\n"
            f"# Documents ({material_kind})\n{material or '(no document was dropped onto the chat)'}\n{extra}"
        )
        return await self.llm([ChatMessage(role="system", content=self._planner_system(inputs)), ChatMessage(role="user", content=user)])

    async def _make_plan(self, objective: str, inputs: Dict[str, Any]) -> Tuple[str, List[Dict[str, str]]]:
        from backend.agent.provider_router import AllProvidersExhausted
        docs = self._read_docs(inputs["docs"])
        budget = self.budget_chars()
        total = sum(len(t) for _, t in docs)
        overhead = len(objective) + sum(len(b) for b in inputs["binaries"]) + 4000
        material, kind = "", "none"
        if docs:
            single = "\n\n".join(f"=== {rel} ===\n{t}" for rel, t in docs)
            if total + overhead <= budget:
                await self.progress("planning", f"Reading documentation ({total // 1000} KB) in one request...")
                try:
                    raw = await self._plan_call(objective, single, "complete text", inputs)
                    return parse_planner_output(raw)
                except AllProvidersExhausted as exc:
                    if not any("too_large" in e or "too large" in e.lower() for e in exc.errors):
                        raise
                    budget //= 2                         # the provider's real limit is lower than assumed: read in chunks
            await self.progress("planning", f"Documentation is large ({total // 1000} KB): reading it in parts...")
            material, kind = await self._condense(objective, docs, budget), "condensed notes from all parts"
        raw = await self._plan_call(objective, material, kind, inputs)
        return parse_planner_output(raw)

    async def _ensure_steps(self, objective: str, inputs: Dict[str, Any], digest: str, steps: List[Dict[str, str]]):
        if steps:
            return digest, steps
        raw = await self.llm([
            ChatMessage(role="system", content=self._planner_system(inputs)),
            ChatMessage(role="user", content=f"# Objective\n{objective}\n\nYour previous answer had no numbered plan. Output the '## Digest' and "
                                             "'## Plan' sections now; the plan must be a numbered list (1. 2. 3. ...)."),
        ])
        d2, s2 = parse_planner_output(raw)
        return d2 or digest, s2 or fallback_plan(bool(inputs["binary_count"]) and self.ghidra_enabled)

    # ---- main entry
    async def prepare(self) -> bool:
        """Returns True when execution may start, False if the user cancelled."""
        objective = (self.task.prompt or "").replace("/replan", "").strip()
        found = discover_inputs(self.workspace, self.documents())
        if not self.needs_planning(found):
            self.state["binaries"] = found["binaries"]
            self.persist()
            return True
        await self.set_status("Planning")
        if found["docs"]:
            await self.post_message("I will plan from the dropped document(s): " + ", ".join(found["docs"]))
        else:
            await self.post_message("No document was dropped onto the chat, so I will plan from your request alone. Drop a TXT, MD or PDF "
                                    "file onto the chat to give me the specification or documentation.")
        digest, steps = await self._make_plan(objective, found)
        digest, steps = await self._ensure_steps(objective, found, digest, steps)

        revision = 0
        while True:
            md = plan_markdown(steps, revision)
            await self.post_message(md)
            payload = {
                "steps": [{"step_number": i, "title": s["title"], "details": s.get("details", "")} for i, s in enumerate(steps, 1)],
                "requires_approval": self.supervised, "revision": revision, "docs": found["docs"],
                "binaries": found["binaries"][:20], "digest_preview": digest[:1500],
            }
            await self.emit("plan_review", payload)
            if not self.supervised:                       # autonomous: show the plan, then go
                break
            # Kept in the session so the review card comes back after a page reload while we wait
            self.state["pending_plan"] = {**payload, "task_id": self.task.id}
            self.persist()
            await self.set_status("Awaiting plan approval")
            await self.progress("idle", "")
            decision = await self.wait_decision()
            if decision.decision == "cancelled":
                self.state.pop("pending_plan", None)
                self.persist()
                return False
            if decision.decision == "approved":
                if decision.steps:
                    steps = [dict(zip(("title", "details"), _split_title(s.strip()))) for s in decision.steps if s and s.strip()] or steps
                break
            revision += 1
            if revision > MAX_REVISIONS:
                break
            await self.set_status("Planning")
            await self.progress("planning", "Revising the plan with your comments...")
            raw = await self.llm([
                ChatMessage(role="system", content=self._planner_system(found)),
                ChatMessage(role="user", content=REVISE_PROMPT.format(plan=plan_markdown(steps), comments=decision.comments or "(no text)")),
            ])
            new_steps = parse_plan_steps(raw)
            if new_steps:
                steps = new_steps
            else:
                await self.post_message("I could not apply those comments to the plan automatically; the previous plan stays. Edit the steps directly or rephrase.")
        self.state.update({
            "objective": objective, "docs": found["docs"], "binaries": found["binaries"], "digest": digest,
            "plan": [{"n": i, "title": s["title"], "details": s.get("details", ""), "status": "pending", "note": ""} for i, s in enumerate(steps, 1)],
            "plan_approved": True,
        })
        self.state.pop("pending_plan", None)
        self.persist()
        await self.record_steps([step_description(s) for s in steps])
        await self.set_status("Running")
        await self.post_message(f"Plan {'approved' if self.supervised else 'accepted'} - starting with step 1 of {len(steps)}.")
        return True

    # ---- tool + prompt block
    async def update_step(self, args: Dict[str, Any]) -> Dict[str, Any]:
        try:
            n = int(args.get("step_number"))
        except (TypeError, ValueError):
            raise ValueError("step_number must be an integer")
        status = str(args.get("status") or "").lower()
        if status not in ("in_progress", "completed", "skipped", "failed"):
            raise ValueError("status must be in_progress, completed, skipped or failed")
        plan = [dict(s) for s in self.active_plan]
        step = next((s for s in plan if s["n"] == n), None)
        if step is None:
            raise ValueError(f"No step {n}. Steps: 1-{len(plan)}")
        step["status"], step["note"] = status, str(args.get("note") or "")[:300]
        self.state["plan"] = plan
        self.persist()
        await self.emit("plan_progress", {"step_number": n, "status": status, "note": step["note"]})
        done = sum(1 for s in plan if s["status"] in ("completed", "skipped"))
        return {"step": n, "status": status, "progress": f"{done}/{len(plan)} steps done"}

    def system_block(self) -> str:
        if not self.state.get("plan_approved"):
            return ""
        lines = [ADVANCED_DIRECTIVE + (ADVANCED_BINARY_DIRECTIVE if self.ghidra_enabled else ""), "", f"Objective: {self.state.get('objective', '')}"]
        if self.state.get("docs"):
            lines.append("Dropped documents (use read_document / list_documents): " + ", ".join(self.state["docs"]))
        if self.state.get("binaries"):
            lines.append("Binaries in the workspace: " + "; ".join(self.state["binaries"][:30]))
        if self.state.get("digest"):
            lines += ["", "### Documentation digest", self.state["digest"]]
        lines += ["", "### Approved plan (current status)"]
        for s in self.active_plan:
            mark = {"pending": " ", "in_progress": ">", "completed": "x", "skipped": "-", "failed": "!"}.get(s["status"], " ")
            lines.append(f"{s['n']}. [{mark}] {s['title']}" + (f" - {s['details']}" if s.get("details") else "")
                         + (f"  => {s['note']}" if s.get("note") else ""))
        nxt = next((s for s in self.active_plan if s["status"] in ("pending", "in_progress")), None)
        lines.append(f"\nNext: step {nxt['n']} - {nxt['title']}." if nxt else
                     "\nAll steps are done: finish with a summary of verified facts, assumptions, open questions and the deliverable paths.")
        return "\n".join(lines)


REController = AdvancedController      # old name
