"""Tests para curator/llm.py — cliente LLM enchufable del curador.

Mocking: monkeypatch de httpx.AsyncClient (disponible como dependencia transitiva de mcp[cli]).
No se usa respx ni pytest-httpx porque no están instalados en este proyecto.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

import curator.llm as llm_mod
from curator.llm import (
    AnthropicProvider,
    OllamaProvider,
    OpenAICompatProvider,
    build_curator_llm,
)


# ---------------------------------------------------------------------------
# Helpers de mocking
# ---------------------------------------------------------------------------


def _mock_http(monkeypatch, json_resp: dict):
    """Parchea httpx.AsyncClient en el módulo curator.llm para devolver json_resp.

    Devuelve mock_client para poder inspeccionar call_args después.
    # Por qué parchear llm_mod.httpx: el módulo ya tiene importado httpx; si
    # parchamos la clase directamente sobre ese atributo de módulo, no afectamos
    # otros módulos que tengan su propio 'import httpx'.
    """
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json = MagicMock(return_value=json_resp)

    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=response)

    cm = AsyncMock()
    cm.__aenter__ = AsyncMock(return_value=mock_client)
    cm.__aexit__ = AsyncMock(return_value=False)

    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", MagicMock(return_value=cm))
    return mock_client


# ---------------------------------------------------------------------------
# Tests por proveedor: request correcta + parseo de respuesta
# ---------------------------------------------------------------------------


async def test_ollama_request_and_parse(monkeypatch):
    """OllamaProvider envía a /api/chat sin streaming y parsea message.content."""
    mock_client = _mock_http(
        monkeypatch,
        {"message": {"role": "assistant", "content": "respuesta ollama"}, "done": True},
    )
    provider = OllamaProvider(base_url="http://localhost:11434", model="llama3")

    result = await provider.complete(system="eres util", user="hola")

    assert result == "respuesta ollama"
    mock_client.post.assert_called_once()
    call = mock_client.post.call_args
    url = call.args[0]
    body = call.kwargs["json"]
    assert url == "http://localhost:11434/api/chat"
    assert body["model"] == "llama3"
    assert body["stream"] is False
    assert {"role": "system", "content": "eres util"} in body["messages"]
    assert {"role": "user", "content": "hola"} in body["messages"]


async def test_openai_compat_bearer_and_parse(monkeypatch):
    """OpenAICompatProvider pone Authorization Bearer y parsea choices[0].message.content."""
    mock_client = _mock_http(
        monkeypatch,
        {"choices": [{"message": {"content": "respuesta openai"}}]},
    )
    provider = OpenAICompatProvider(
        base_url="http://api.example.com",
        model="gpt-4o",
        api_key="sk-test",
    )

    result = await provider.complete(system="sys prompt", user="user msg")

    assert result == "respuesta openai"
    mock_client.post.assert_called_once()
    call = mock_client.post.call_args
    url = call.args[0]
    body = call.kwargs["json"]
    headers = call.kwargs.get("headers", {})
    assert url == "http://api.example.com/v1/chat/completions"
    assert body["model"] == "gpt-4o"
    assert body["stream"] is False
    assert {"role": "system", "content": "sys prompt"} in body["messages"]
    assert {"role": "user", "content": "user msg"} in body["messages"]
    assert headers.get("Authorization") == "Bearer sk-test"


async def test_anthropic_messages_and_parse(monkeypatch):
    """AnthropicProvider envía a /v1/messages con x-api-key + anthropic-version y parsea content[0].text."""
    mock_client = _mock_http(
        monkeypatch,
        {"content": [{"type": "text", "text": "respuesta anthropic"}]},
    )
    provider = AnthropicProvider(
        base_url="https://api.anthropic.com",
        model="claude-3-5-sonnet-20241022",
        api_key="ant-key",
    )

    result = await provider.complete(system="eres un curador", user="revisa este texto")

    assert result == "respuesta anthropic"
    mock_client.post.assert_called_once()
    call = mock_client.post.call_args
    url = call.args[0]
    body = call.kwargs["json"]
    headers = call.kwargs.get("headers", {})
    assert url == "https://api.anthropic.com/v1/messages"
    assert body["model"] == "claude-3-5-sonnet-20241022"
    # system va en el body top-level, no en messages (formato Anthropic)
    assert body["system"] == "eres un curador"
    assert body["messages"] == [{"role": "user", "content": "revisa este texto"}]
    assert "max_tokens" in body
    assert headers.get("x-api-key") == "ant-key"
    assert headers.get("anthropic-version") == "2023-06-01"


# ---------------------------------------------------------------------------
# Tests de la fábrica build_curator_llm
# ---------------------------------------------------------------------------


def test_factory_builds_ollama():
    """build_curator_llm devuelve OllamaProvider para provider='ollama'."""
    provider = build_curator_llm(
        {"provider": "ollama", "base_url": "http://localhost:11434", "model": "llama3"}
    )
    assert isinstance(provider, OllamaProvider)


def test_factory_builds_openai():
    """build_curator_llm devuelve OpenAICompatProvider para provider='openai'."""
    provider = build_curator_llm(
        {
            "provider": "openai",
            "base_url": "http://api.example.com",
            "model": "gpt-4o",
            "api_key": "sk-test",
        }
    )
    assert isinstance(provider, OpenAICompatProvider)


def test_factory_builds_anthropic():
    """build_curator_llm devuelve AnthropicProvider para provider='anthropic'."""
    provider = build_curator_llm(
        {
            "provider": "anthropic",
            "base_url": "https://api.anthropic.com",
            "model": "claude-3-5-sonnet-20241022",
            "api_key": "ant-key",
        }
    )
    assert isinstance(provider, AnthropicProvider)


def test_factory_unknown_returns_none():
    """build_curator_llm devuelve None para un proveedor desconocido."""
    result = build_curator_llm(
        {"provider": "misterio", "base_url": "http://x", "model": "m"}
    )
    assert result is None


def test_factory_missing_base_url_returns_none():
    """build_curator_llm devuelve None si falta base_url (config esencial)."""
    result = build_curator_llm({"provider": "ollama", "model": "llama3"})
    assert result is None


def test_factory_missing_api_key_for_openai_returns_none():
    """build_curator_llm devuelve None para openai sin api_key."""
    result = build_curator_llm(
        {"provider": "openai", "base_url": "http://x", "model": "m"}
    )
    assert result is None


def test_factory_missing_model_returns_none():
    """build_curator_llm devuelve None si falta model (config esencial)."""
    result = build_curator_llm({"provider": "ollama", "base_url": "http://x"})
    assert result is None


def test_factory_not_dict_returns_none():
    """build_curator_llm devuelve None si cfg no es dict."""
    assert build_curator_llm("ollama") is None
    assert build_curator_llm(None) is None


def test_factory_whitespace_values_treated_as_absent():
    """build_curator_llm trata strings con solo espacios como ausentes."""
    result = build_curator_llm(
        {"provider": "ollama", "base_url": "   ", "model": "llama3"}
    )
    assert result is None


def test_factory_non_string_base_url_returns_none():
    """build_curator_llm rechaza base_url numérica (no es str)."""
    result = build_curator_llm(
        {"provider": "ollama", "base_url": 42, "model": "llama3"}
    )
    assert result is None


# ---------------------------------------------------------------------------
# Tests de URL building
# ---------------------------------------------------------------------------


async def test_openai_base_url_with_v1_suffix_no_duplicate(monkeypatch):
    """OpenAICompatProvider no duplica /v1 si base_url ya termina en /v1."""
    mock_client = _mock_http(
        monkeypatch,
        {"choices": [{"message": {"content": "ok"}}]},
    )
    provider = OpenAICompatProvider(
        base_url="http://api.example.com/v1",
        model="gpt-4o",
        api_key="sk-test",
    )
    await provider.complete(system="sys", user="usr")
    url = mock_client.post.call_args.args[0]
    assert url == "http://api.example.com/v1/chat/completions"


async def test_openai_base_url_with_v1_trailing_slash_no_duplicate(monkeypatch):
    """OpenAICompatProvider elimina también el / final antes de quitar /v1."""
    mock_client = _mock_http(
        monkeypatch,
        {"choices": [{"message": {"content": "ok"}}]},
    )
    provider = OpenAICompatProvider(
        base_url="http://api.example.com/v1/",
        model="gpt-4o",
        api_key="sk-test",
    )
    await provider.complete(system="sys", user="usr")
    url = mock_client.post.call_args.args[0]
    assert url == "http://api.example.com/v1/chat/completions"


# ---------------------------------------------------------------------------
# Tests de parseo de errores (body inesperado con 200 OK)
# ---------------------------------------------------------------------------


async def test_ollama_bad_body_raises_value_error(monkeypatch):
    """OllamaProvider con body sin 'message' (200 OK) lanza ValueError descriptivo."""
    _mock_http(monkeypatch, {"error": "model not found"})
    provider = OllamaProvider(base_url="http://localhost:11434", model="missing")
    with pytest.raises(ValueError, match="OllamaProvider"):
        await provider.complete(system="sys", user="usr")


async def test_openai_content_null_raises_value_error(monkeypatch):
    """OpenAICompatProvider con content null lanza ValueError (no devuelve None)."""
    _mock_http(monkeypatch, {"choices": [{"message": {"content": None}}]})
    provider = OpenAICompatProvider(base_url="http://x", model="m", api_key="k")
    with pytest.raises(ValueError, match="OpenAICompatProvider"):
        await provider.complete(system="sys", user="usr")


async def test_openai_choices_empty_raises_value_error(monkeypatch):
    """OpenAICompatProvider con choices=[] lanza ValueError."""
    _mock_http(monkeypatch, {"choices": []})
    provider = OpenAICompatProvider(base_url="http://x", model="m", api_key="k")
    with pytest.raises(ValueError, match="OpenAICompatProvider"):
        await provider.complete(system="sys", user="usr")


async def test_anthropic_content_empty_raises_value_error(monkeypatch):
    """AnthropicProvider con content=[] (ningún bloque text) lanza ValueError."""
    _mock_http(monkeypatch, {"content": []})
    provider = AnthropicProvider(
        base_url="https://api.anthropic.com", model="m", api_key="k"
    )
    with pytest.raises(ValueError, match="AnthropicProvider"):
        await provider.complete(system="sys", user="usr")


async def test_anthropic_multiple_text_blocks_concatenated(monkeypatch):
    """AnthropicProvider concatena el texto de TODOS los bloques de tipo text."""
    _mock_http(
        monkeypatch,
        {
            "content": [
                {"type": "text", "text": "parte uno "},
                {"type": "tool_use", "id": "x"},
                {"type": "text", "text": "parte dos"},
            ]
        },
    )
    provider = AnthropicProvider(
        base_url="https://api.anthropic.com", model="m", api_key="k"
    )
    result = await provider.complete(system="sys", user="usr")
    assert result == "parte uno parte dos"


async def test_factory_invalid_max_tokens_uses_config_default(monkeypatch):
    """build_curator_llm con max_tokens inválido usa CURATOR_LLM_MAX_TOKENS del config."""
    mock_client = _mock_http(
        monkeypatch,
        {"content": [{"type": "text", "text": "ok"}]},
    )
    provider = build_curator_llm(
        {
            "provider": "anthropic",
            "base_url": "https://api.anthropic.com",
            "model": "m",
            "api_key": "k",
            "max_tokens": -1,
        }
    )
    assert isinstance(provider, AnthropicProvider)
    await provider.complete(system="sys", user="usr")
    body = mock_client.post.call_args.kwargs["json"]
    assert body["max_tokens"] == 4096  # default de CURATOR_LLM_MAX_TOKENS


# ---------------------------------------------------------------------------
# Tests de params por proveedor (Task 4)
# ---------------------------------------------------------------------------


async def test_ollama_params_placed_in_options(monkeypatch):
    """OllamaProvider con params los coloca bajo 'options' en el body."""
    mock_client = _mock_http(
        monkeypatch,
        {"message": {"role": "assistant", "content": "ok"}, "done": True},
    )
    provider = OllamaProvider(
        base_url="http://localhost:11434",
        model="llama3",
        params={"num_ctx": 2048, "temperature": 0.7},
    )

    await provider.complete(system="sys", user="usr")

    body = mock_client.post.call_args.kwargs["json"]
    assert "options" in body
    assert body["options"]["num_ctx"] == 2048
    assert body["options"]["temperature"] == 0.7


async def test_ollama_no_params_no_options_key(monkeypatch):
    """OllamaProvider sin params no incluye 'options' en el body (sin regresión)."""
    mock_client = _mock_http(
        monkeypatch,
        {"message": {"role": "assistant", "content": "ok"}, "done": True},
    )
    provider = OllamaProvider(base_url="http://localhost:11434", model="llama3")

    await provider.complete(system="sys", user="usr")

    body = mock_client.post.call_args.kwargs["json"]
    assert "options" not in body


async def test_openai_params_placed_at_top_level(monkeypatch):
    """OpenAICompatProvider con params los coloca al nivel superior del body."""
    mock_client = _mock_http(
        monkeypatch,
        {"choices": [{"message": {"content": "ok"}}]},
    )
    provider = OpenAICompatProvider(
        base_url="http://api.example.com",
        model="gpt-4o",
        api_key="sk-test",
        params={"temperature": 0.5, "top_p": 0.9},
    )

    await provider.complete(system="sys", user="usr")

    body = mock_client.post.call_args.kwargs["json"]
    assert body["temperature"] == 0.5
    assert body["top_p"] == 0.9


async def test_openai_no_params_body_has_only_base_keys(monkeypatch):
    """OpenAICompatProvider sin params el body solo tiene model, messages, stream (sin regresión)."""
    mock_client = _mock_http(
        monkeypatch,
        {"choices": [{"message": {"content": "ok"}}]},
    )
    provider = OpenAICompatProvider(
        base_url="http://api.example.com",
        model="gpt-4o",
        api_key="sk-test",
    )

    await provider.complete(system="sys", user="usr")

    body = mock_client.post.call_args.kwargs["json"]
    assert set(body.keys()) == {"model", "messages", "stream"}


async def test_anthropic_params_max_tokens_overrides_instance(monkeypatch):
    """AnthropicProvider: max_tokens de params tiene precedencia sobre self._max_tokens."""
    mock_client = _mock_http(
        monkeypatch,
        {"content": [{"type": "text", "text": "ok"}]},
    )
    provider = AnthropicProvider(
        base_url="https://api.anthropic.com",
        model="claude-3-5-sonnet-20241022",
        api_key="ant-key",
        max_tokens=4096,
        params={"max_tokens": 512},
    )

    await provider.complete(system="sys", user="usr")

    body = mock_client.post.call_args.kwargs["json"]
    assert body["max_tokens"] == 512


async def test_anthropic_params_non_max_tokens_at_top_level(monkeypatch):
    """AnthropicProvider: params distintos de max_tokens se colocan al nivel superior."""
    mock_client = _mock_http(
        monkeypatch,
        {"content": [{"type": "text", "text": "ok"}]},
    )
    provider = AnthropicProvider(
        base_url="https://api.anthropic.com",
        model="claude-3-5-sonnet-20241022",
        api_key="ant-key",
        params={"temperature": 0.8, "top_k": 10},
    )

    await provider.complete(system="sys", user="usr")

    body = mock_client.post.call_args.kwargs["json"]
    assert body["temperature"] == 0.8
    assert body["top_k"] == 10


async def test_anthropic_params_mixed_max_tokens_not_duplicated(monkeypatch):
    """AnthropicProvider: max_tokens va en body.max_tokens; no queda también como clave extra."""
    mock_client = _mock_http(
        monkeypatch,
        {"content": [{"type": "text", "text": "ok"}]},
    )
    provider = AnthropicProvider(
        base_url="https://api.anthropic.com",
        model="claude-3-5-sonnet-20241022",
        api_key="ant-key",
        params={"max_tokens": 1000, "temperature": 0.5},
    )

    await provider.complete(system="sys", user="usr")

    body = mock_client.post.call_args.kwargs["json"]
    assert body["max_tokens"] == 1000
    assert body["temperature"] == 0.5
    # max_tokens se gestionó vía body["max_tokens"], no queda como clave suelta extra
    expected_keys = {"model", "max_tokens", "messages", "system", "temperature"}
    assert set(body.keys()) == expected_keys


async def test_anthropic_no_params_body_has_only_base_keys(monkeypatch):
    """AnthropicProvider sin params el body solo tiene las claves base (sin regresión)."""
    mock_client = _mock_http(
        monkeypatch,
        {"content": [{"type": "text", "text": "ok"}]},
    )
    provider = AnthropicProvider(
        base_url="https://api.anthropic.com",
        model="claude-3-5-sonnet-20241022",
        api_key="ant-key",
    )

    await provider.complete(system="sys", user="usr")

    body = mock_client.post.call_args.kwargs["json"]
    assert set(body.keys()) == {"model", "max_tokens", "messages", "system"}


# ---------------------------------------------------------------------------
# Tests de fábrica: propagación de params (Task 4)
# ---------------------------------------------------------------------------


def test_factory_passes_params_to_ollama():
    """build_curator_llm pasa params al constructor de OllamaProvider."""
    provider = build_curator_llm(
        {
            "provider": "ollama",
            "base_url": "http://localhost:11434",
            "model": "llama3",
            "params": {"num_ctx": 4096},
        }
    )
    assert isinstance(provider, OllamaProvider)
    assert provider._params == {"num_ctx": 4096}


def test_factory_passes_params_to_openai():
    """build_curator_llm pasa params al constructor de OpenAICompatProvider."""
    provider = build_curator_llm(
        {
            "provider": "openai",
            "base_url": "http://api.example.com",
            "model": "gpt-4o",
            "api_key": "sk-test",
            "params": {"temperature": 0.3},
        }
    )
    assert isinstance(provider, OpenAICompatProvider)
    assert provider._params == {"temperature": 0.3}


def test_factory_passes_params_to_anthropic():
    """build_curator_llm pasa params al constructor de AnthropicProvider."""
    provider = build_curator_llm(
        {
            "provider": "anthropic",
            "base_url": "https://api.anthropic.com",
            "model": "claude-3-5-sonnet-20241022",
            "api_key": "ant-key",
            "params": {"top_k": 5},
        }
    )
    assert isinstance(provider, AnthropicProvider)
    assert provider._params == {"top_k": 5}


def test_factory_non_dict_params_becomes_empty_ollama():
    """build_curator_llm con params no-dict pasa {} al constructor de OllamaProvider."""
    provider = build_curator_llm(
        {
            "provider": "ollama",
            "base_url": "http://localhost:11434",
            "model": "llama3",
            "params": "invalid",
        }
    )
    assert isinstance(provider, OllamaProvider)
    assert provider._params == {}


def test_factory_absent_params_becomes_empty_openai():
    """build_curator_llm sin clave params pasa {} al constructor de OpenAICompatProvider."""
    provider = build_curator_llm(
        {
            "provider": "openai",
            "base_url": "http://api.example.com",
            "model": "gpt-4o",
            "api_key": "sk-test",
        }
    )
    assert isinstance(provider, OpenAICompatProvider)
    assert provider._params == {}
