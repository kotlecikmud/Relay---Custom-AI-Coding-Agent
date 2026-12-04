from types import SimpleNamespace

from backend.context.manager import (
    AgentPromptSettings,
    ContextManager,
    DEFAULT_RULES,
    PROMPT_SECTION_DEFAULTS,
)


def _project():
    return SimpleNamespace(
        name="Demo", path="/tmp/demo", detected_languages=["Python"], detected_frameworks=[]
    )


def test_default_prompt_no_longer_forbids_dpc():
    prompt = ContextManager.build_system_prompt(_project(), [])
    assert "DPC" not in prompt
    assert "Rules & Policies:" in prompt
    assert DEFAULT_RULES in prompt


def test_overrides_replace_sections():
    prompt = ContextManager.build_system_prompt(
        _project(), [], overrides={"system_prompt": "You are Relay.", "rules": "1. Be brief."}
    )
    assert prompt.startswith("You are Relay.")
    assert "1. Be brief." in prompt
    assert DEFAULT_RULES not in prompt
    # untouched section falls back to the default
    assert PROMPT_SECTION_DEFAULTS["guidance"] in prompt


def test_blank_override_falls_back_to_default():
    prompt = ContextManager.build_system_prompt(_project(), [], overrides={"rules": "   "})
    assert DEFAULT_RULES in prompt


def test_save_get_and_reset_roundtrip(isolated_db):
    db = isolated_db()
    try:
        assert AgentPromptSettings.get_overrides(db) == {}

        AgentPromptSettings.save(db, {"rules": "1. Custom rule.\r\n2. Another."})
        assert AgentPromptSettings.get_overrides(db) == {"rules": "1. Custom rule.\n2. Another."}
        assert AgentPromptSettings.get_effective(db)["system_prompt"] == PROMPT_SECTION_DEFAULTS["system_prompt"]

        # saving the default text, or blank, clears the override
        AgentPromptSettings.save(db, {"rules": DEFAULT_RULES})
        assert AgentPromptSettings.get_overrides(db) == {}

        AgentPromptSettings.save(db, {"rules": "x", "system_prompt": "y"})
        AgentPromptSettings.reset(db, ["rules"])
        assert AgentPromptSettings.get_overrides(db) == {"system_prompt": "y"}
        AgentPromptSettings.reset(db)
        assert AgentPromptSettings.get_overrides(db) == {}
    finally:
        db.close()


def test_oversized_section_rejected(isolated_db):
    db = isolated_db()
    try:
        try:
            AgentPromptSettings.save(db, {"rules": "a" * 25000})
            raised = False
        except ValueError:
            raised = True
        assert raised
    finally:
        db.close()
