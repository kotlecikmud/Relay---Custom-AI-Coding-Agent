import base64

import pytest

from backend.agent.images import ImageError, MAX_IMAGES, normalize_images
from backend.api.schemas import ImageIn
from backend.providers.anthropic_provider import AnthropicProvider
from backend.providers.base import ChatMessage, ImageAttachment
from backend.providers.gemini_provider import GeminiProvider
from backend.providers.ollama_provider import OllamaProvider
from backend.providers.openai_provider import OpenAICompatibleProvider

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 32).decode()


def msg():
    return ChatMessage(role="user", content="match this design", images=[ImageAttachment(mime="image/png", data=PNG, name="a.png")])


def test_normalize_accepts_data_url_and_rejects_bad_input():
    ok = normalize_images([ImageIn(mime="", data=f"data:image/png;base64,{PNG}", name="x.png")])
    assert ok == [{"mime": "image/png", "data": PNG, "name": "x.png"}]
    with pytest.raises(ImageError):
        normalize_images([ImageIn(mime="application/pdf", data=PNG)])
    with pytest.raises(ImageError):
        normalize_images([ImageIn(mime="image/png", data="not base64!!")])
    with pytest.raises(ImageError):
        normalize_images([ImageIn(mime="image/png", data=PNG)] * (MAX_IMAGES + 1))


def test_openai_format():
    out = OpenAICompatibleProvider()._convert_messages([msg()])[0]["content"]
    assert out[0]["type"] == "text" and out[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_gemini_format():
    _, contents = GeminiProvider(api_key="k")._build_contents([msg()])
    assert contents[0]["parts"][1]["inlineData"] == {"mimeType": "image/png", "data": PNG}


def test_ollama_format():
    out = OllamaProvider()._convert([msg()], native_tools=True)[0]
    assert out["images"] == [PNG]


async def test_anthropic_format(monkeypatch):
    captured = {}

    class Resp:
        status_code = 200
        headers = {}
        text = ""
        def json(self): return {"content": [{"type": "text", "text": "ok"}], "usage": {}}

    class Client:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, headers=None, json=None):
            captured.update(json); return Resp()

    import backend.providers.anthropic_provider as ap
    monkeypatch.setattr(ap.httpx, "AsyncClient", Client)
    await AnthropicProvider(api_key="k").chat_complete([msg()])
    blocks = captured["messages"][0]["content"]
    assert blocks[0]["type"] == "image" and blocks[0]["source"]["media_type"] == "image/png" and blocks[1]["type"] == "text"
