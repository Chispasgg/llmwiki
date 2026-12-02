"""Cliente LLM enchufable para el agente curador.

Tres proveedores (Ollama, OpenAI-compatible, Anthropic) + fábrica.
Usa httpx crudo, sin streaming: una sola llamada POST → texto de respuesta.
No importa nada de api/; el aislamiento de módulos se mantiene completo.
"""

from __future__ import annotations

import logging
from typing import Protocol

import httpx

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT = 10.0  # segundos para establecer la conexión TCP
_READ_TIMEOUT = 120.0  # segundos para leer la respuesta completa
_DEFAULT_MAX_TOKENS = 4096  # máximo de tokens de salida para AnthropicProvider


class CuratorLLM(Protocol):
    """Interfaz de cliente LLM para el curador: una llamada no-streaming."""

    async def complete(self, system: str, user: str) -> str:
        """Envía system + user al LLM y devuelve el texto de la respuesta."""
        ...


# ---------------------------------------------------------------------------
# Implementaciones concretas
# ---------------------------------------------------------------------------


class OllamaProvider:
    """Proveedor Ollama (non-streaming).

    POST {base_url}/api/chat con stream=False.
    Parsea: response["message"]["content"].
    """

    def __init__(self, base_url: str, model: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model

    async def complete(self, system: str, user: str) -> str:
        endpoint = f"{self._base_url}/api/chat"
        body = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
        }
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(_READ_TIMEOUT, connect=_CONNECT_TIMEOUT)
        ) as client:
            response = await client.post(endpoint, json=body)
            response.raise_for_status()
            return response.json()["message"]["content"]


class OpenAICompatProvider:
    """Proveedor OpenAI-compatible (non-streaming).

    POST {base_url}/v1/chat/completions con stream=False.
    Header: Authorization: Bearer {api_key}.
    Parsea: response["choices"][0]["message"]["content"].
    """

    def __init__(self, base_url: str, model: str, api_key: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key

    async def complete(self, system: str, user: str) -> str:
        endpoint = f"{self._base_url}/v1/chat/completions"
        body = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(_READ_TIMEOUT, connect=_CONNECT_TIMEOUT)
        ) as client:
            response = await client.post(endpoint, json=body, headers=headers)
            response.raise_for_status()
            return response.json()["choices"][0]["message"]["content"]


class AnthropicProvider:
    """Proveedor Anthropic Messages API (non-streaming).

    POST {base_url}/v1/messages.
    Headers: x-api-key + anthropic-version: 2023-06-01.
    El campo system va en el body top-level (formato Anthropic), no en messages.
    Parsea: response["content"][0]["text"].
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        max_tokens: int = _DEFAULT_MAX_TOKENS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._max_tokens = max_tokens

    async def complete(self, system: str, user: str) -> str:
        endpoint = f"{self._base_url}/v1/messages"
        body = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "messages": [{"role": "user", "content": user}],
            "system": system,
        }
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
        }
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(_READ_TIMEOUT, connect=_CONNECT_TIMEOUT)
        ) as client:
            response = await client.post(endpoint, json=body, headers=headers)
            response.raise_for_status()
            return response.json()["content"][0]["text"]


# ---------------------------------------------------------------------------
# Fábrica
# ---------------------------------------------------------------------------


def build_curator_llm(cfg: dict) -> "CuratorLLM | None":
    """Fábrica de proveedores LLM para el curador a partir de un dict resuelto.

    cfg esperado:
        provider  : 'ollama' | 'openai' | 'anthropic'
        base_url  : URL base del servicio (obligatorio)
        model     : nombre del modelo (obligatorio)
        api_key   : clave de API (obligatorio para openai y anthropic)
        max_tokens: máximo de tokens de salida (opcional; solo Anthropic; default 4096)

    Devuelve None si el proveedor es desconocido o falta configuración esencial.
    """
    provider = cfg.get("provider", "")
    base_url = cfg.get("base_url", "")
    model = cfg.get("model", "")
    api_key = cfg.get("api_key", "")

    if not base_url or not model:
        logger.warning("build_curator_llm: base_url y model son obligatorios")
        return None

    if provider == "ollama":
        return OllamaProvider(base_url, model)

    if provider == "openai":
        if not api_key:
            logger.warning(
                "build_curator_llm: api_key obligatoria para proveedor openai"
            )
            return None
        return OpenAICompatProvider(base_url, model, api_key)

    if provider == "anthropic":
        if not api_key:
            logger.warning(
                "build_curator_llm: api_key obligatoria para proveedor anthropic"
            )
            return None
        return AnthropicProvider(
            base_url, model, api_key, cfg.get("max_tokens", _DEFAULT_MAX_TOKENS)
        )

    logger.warning("build_curator_llm: proveedor desconocido %r", provider)
    return None
