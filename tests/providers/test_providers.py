import pytest
from backend.providers.base import ChatMessage, ToolDefinition
from backend.providers.mock_provider import MockProvider
from backend.providers.registry import provider_registry

@pytest.mark.asyncio
async def test_mock_provider_lifecycle():
    mock = MockProvider()
    messages = [ChatMessage(role="user", content="List repository files")]
    tools = [ToolDefinition(name="list_dir", description="List directory contents", parameters={})]

    # Step 1: Planning and tool call
    resp1 = await mock.chat_complete(messages, tools=tools)
    assert resp1.finish_reason == "tool_calls"
    assert len(resp1.tool_calls) == 1
    assert resp1.tool_calls[0].name == "list_dir"
    assert resp1.usage.is_simulated is True

    # Step 2: Tool execution result feeding
    messages.append(ChatMessage(role="assistant", content=resp1.content, tool_calls=resp1.tool_calls))
    messages.append(ChatMessage(role="tool", content='{"files": ["foo.py"]}', tool_call_id=resp1.tool_calls[0].id))

    resp2 = await mock.chat_complete(messages, tools=tools)
    assert resp2.finish_reason == "stop"
    assert len(resp2.tool_calls) == 0
    assert "completed" in resp2.content.lower()

@pytest.mark.asyncio
async def test_mock_provider_simulated_errors():
    mock_rate = MockProvider(simulate_error="rate_limit")
    with pytest.raises(RuntimeError) as exc:
        await mock_rate.chat_complete([ChatMessage(role="user", content="hi")])
    assert "Rate limit" in str(exc.value)

    mock_auth = MockProvider(simulate_error="auth_error")
    with pytest.raises(PermissionError) as exc:
        await mock_auth.chat_complete([ChatMessage(role="user", content="hi")])
    assert "Unauthorized" in str(exc.value)

def test_provider_registry():
    prov = provider_registry.get_provider("mock")
    assert prov.provider_name == "mock"
    prov_openai = provider_registry.get_provider("openai")
    assert prov_openai.provider_name == "openai"
