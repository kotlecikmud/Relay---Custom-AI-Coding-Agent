"""Reverse-engineering helpers: plan parsing, chunking, input discovery, context budgets."""
from backend.agent.reverse_engineering import (
    chunk_markdown, context_budget_chars, discover_inputs, fallback_plan, parse_plan_steps, parse_planner_output, plan_markdown,
)
from backend.config.settings import settings


def test_plan_parsing_handles_titles_continuations_and_numbering_styles():
    text = ("## Digest\n- bus X, command 0x10\n\n## Plan\n"
            "1. **Import binaries** - ghidra_import bin/*.dll. Deliverable: notes.\n   (continues on the next line)\n"
            "2) Map strings - search '1394'\n3. Design the Python architecture\n")
    digest, steps = parse_planner_output(text)
    assert digest == "- bus X, command 0x10"
    assert [s["title"] for s in steps] == ["Import binaries", "Map strings", "Design the Python architecture"]
    assert "continues on the next line" in steps[0]["details"] and steps[1]["details"] == "search '1394'"


def test_output_without_headers_still_yields_a_plan_and_garbage_yields_none():
    assert len(parse_planner_output("1. a\n2. b\n")[1]) == 2
    assert parse_planner_output("I cannot help with that.")[1] == []
    assert len(fallback_plan()) >= 8 and plan_markdown(fallback_plan()).startswith("**Reverse-engineering plan**")


def test_chunking_respects_the_limit_keeps_content_and_prefers_headings():
    doc = "".join(f"## Part {i}\n" + ("word " * 300) + "\n\n" for i in range(10))
    chunks = chunk_markdown(doc, 4000)
    assert all(len(c) <= 4000 for c in chunks) and len(chunks) >= 4
    assert "".join(chunks).replace("\n", "").replace(" ", "") == doc.replace("\n", "").replace(" ", "")
    assert chunks[0].startswith("## Part 0")
    assert chunk_markdown("short", 4000) == ["short"]
    assert all(len(c) <= 2000 for c in chunk_markdown("x" * 9000, 2000))           # one giant block is cut hard


def test_discovery_prefers_named_docs_then_workspace_markdown_and_lists_binaries(tmp_path):
    (tmp_path / "docs").mkdir(); (tmp_path / "bin").mkdir(); (tmp_path / "node_modules").mkdir(); (tmp_path / "analysis").mkdir()
    (tmp_path / "docs" / "scanner.md").write_text("x"); (tmp_path / "README.md").write_text("x")
    (tmp_path / "node_modules" / "junk.md").write_text("x"); (tmp_path / "analysis" / "mine.md").write_text("x")
    (tmp_path / "bin" / "scan.dll").write_bytes(b"MZ" * 600); (tmp_path / "bin" / "ctl.exe").write_bytes(b"MZ")
    named = discover_inputs(tmp_path, "Read docs/scanner.md and analyse the dlls")
    assert named["docs"] == ["docs/scanner.md"] and named["docs_named_by_user"]
    auto = discover_inputs(tmp_path, "analyse the dlls")
    assert set(auto["docs"]) == {"README.md", "docs/scanner.md"} and not auto["docs_named_by_user"]
    assert sorted(b.split(" ")[0] for b in auto["binaries"]) == ["bin/ctl.exe", "bin/scan.dll"]
    assert discover_inputs(tmp_path, "read ../outside.md")["docs_named_by_user"] is False       # cannot escape the workspace


def test_context_budget_follows_the_model(monkeypatch):
    monkeypatch.setattr(settings, "ollama_num_ctx", 32768)
    assert context_budget_chars("ollama", "qwen") > 40_000
    assert context_budget_chars("gemini", None) > context_budget_chars("groq", None)
    assert context_budget_chars("openai", "gpt-4o-mini") < context_budget_chars("openai", "gpt-4o")
