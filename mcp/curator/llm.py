"""Cliente LLM enchufable para el agente curador.

Tres proveedores (Ollama, OpenAI-compatible, Anthropic) + fábrica.
Usa httpx crudo, sin streaming: una sola llamada POST → texto de respuesta.
No importa nada de api/; el aislamiento de módulos se mantiene completo.
"""

from __future__ import annotations

import logging
from typing import Protocol

import httpx

from config import settings

logger = logging.getLogger(__name__)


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
    Un 200 con estructura inesperada lanza ValueError descriptivo.
    """

    def __init__(self, base_url: str, model: str, params: dict | None = None) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._params = dict(params) if params else {}

    async def complete(self, system: str, user: str) -> str:
        endpoint = f"{self._base_url}/api/chat"
        body: dict = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
        }
        # Los parámetros de inferencia de Ollama van bajo "options"
        if self._params:
            body["options"] = {**self._params}
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(
                settings.CURATOR_LLM_READ_TIMEOUT,
                connect=settings.CURATOR_LLM_CONNECT_TIMEOUT,
            )
        ) as client:
            response = await client.post(endpoint, json=body)
            response.raise_for_status()
            data = response.json()
            try:
                return data["message"]["content"]
            except (KeyError, TypeError) as exc:
                raise ValueError(
                    f"OllamaProvider: respuesta inesperada — {exc}; "
                    f"body: {str(data)[:200]}"
                ) from exc


class OpenAICompatProvider:
    """Proveedor OpenAI-compatible (non-streaming).

    POST {base_url}/v1/chat/completions con stream=False.
    Header: Authorization: Bearer {api_key}.
    Parsea: response["choices"][0]["message"]["content"].
    Un 200 con estructura inesperada o content=None lanza ValueError descriptivo.
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        params: dict | None = None,
    ) -> None:
        # Normaliza: quita / final y el sufijo /v1 (si existe) para evitar
        # construir /v1/v1/chat/completions cuando se pasa el SDK-style URL.
        url = base_url.rstrip("/")
        if url.endswith("/v1"):
            url = url[:-3]
        self._base_url = url
        self._model = model
        self._api_key = api_key
        self._params = dict(params) if params else {}

    async def complete(self, system: str, user: str) -> str:
        endpoint = f"{self._base_url}/v1/chat/completions"
        body: dict = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
        }
        # Params asumidos ya saneados por validate_params (T2); no deben incluir
        # claves base como 'model', 'messages' o 'stream'.
        if self._params:
            body.update(self._params)
        headers = {"Authorization": f"Bearer {self._api_key}"}
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(
                settings.CURATOR_LLM_READ_TIMEOUT,
                connect=settings.CURATOR_LLM_CONNECT_TIMEOUT,
            )
        ) as client:
            response = await client.post(endpoint, json=body, headers=headers)
            response.raise_for_status()
            data = response.json()
            try:
                content = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise ValueError(
                    f"OpenAICompatProvider: respuesta inesperada — {exc}; "
                    f"body: {str(data)[:200]}"
                ) from exc
            if content is None:
                raise ValueError(
                    f"OpenAICompatProvider: content es None; body: {str(data)[:200]}"
                )
            return content


class AnthropicProvider:
    """Proveedor Anthropic Messages API (non-streaming).

    POST {base_url}/v1/messages.
    Headers: x-api-key + anthropic-version: 2023-06-01.
    El campo system va en el body top-level (formato Anthropic), no en messages.
    Parsea: concatena el text de todos los bloques de tipo 'text' en content[].
    Un 200 sin bloques de texto lanza ValueError descriptivo.
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str,
        max_tokens: int = settings.CURATOR_LLM_MAX_TOKENS,
        params: dict | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._max_tokens = max_tokens
        self._params = dict(params) if params else {}

    async def complete(self, system: str, user: str) -> str:
        endpoint = f"{self._base_url}/v1/messages"
        # max_tokens de params tiene precedencia; el resto de params va al nivel superior.
        # Params asumidos ya saneados por validate_params (T2); no deben incluir
        # claves base como 'model', 'messages' o 'system'.
        effective_max_tokens = self._params.get("max_tokens", self._max_tokens)
        extra_params = {k: v for k, v in self._params.items() if k != "max_tokens"}
        body: dict = {
            "model": self._model,
            "max_tokens": effective_max_tokens,
            "messages": [{"role": "user", "content": user}],
            "system": system,
            **extra_params,
        }
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
        }
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(
                settings.CURATOR_LLM_READ_TIMEOUT,
                connect=settings.CURATOR_LLM_CONNECT_TIMEOUT,
            )
        ) as client:
            response = await client.post(endpoint, json=body, headers=headers)
            response.raise_for_status()
            data = response.json()
            try:
                blocks = data["content"]
                texts = [b["text"] for b in blocks if b.get("type") == "text"]
            except (KeyError, TypeError) as exc:
                raise ValueError(
                    f"AnthropicProvider: respuesta inesperada — {exc}; "
                    f"body: {str(data)[:200]}"
                ) from exc
            if not texts:
                raise ValueError(
                    f"AnthropicProvider: no hay bloques de tipo text; "
                    f"body: {str(data)[:200]}"
                )
            return "".join(texts)


# ---------------------------------------------------------------------------
# Fábrica
# ---------------------------------------------------------------------------


def build_curator_llm(cfg: dict) -> "CuratorLLM | None":
    """Fábrica de proveedores LLM para el curador a partir de un dict resuelto.

    cfg esperado:
        provider  : 'ollama' | 'openai' | 'anthropic'
        base_url  : URL base del servicio (str no vacío, obligatorio)
        model     : nombre del modelo (str no vacío, obligatorio)
        api_key   : clave de API (obligatorio para openai y anthropic)
        max_tokens: tokens de salida (int > 0, opcional; default CURATOR_LLM_MAX_TOKENS)
        params    : parámetros de inferencia (dict, opcional; default {})

    Devuelve None si cfg no es dict, el proveedor es desconocido, o falta
    configuración esencial. Nunca lanza excepción.
    """
    if not isinstance(cfg, dict):
        logger.warning("build_curator_llm: cfg debe ser un dict")
        return None

    # Validar tipos de los campos string obligatorios antes de llamar a .strip()
    raw_base_url = cfg.get("base_url", "")
    raw_model = cfg.get("model", "")
    if not isinstance(raw_base_url, str) or not isinstance(raw_model, str):
        logger.warning(
            "build_curator_llm: base_url y model deben ser strings; "
            "recibido base_url=%r model=%r",
            type(raw_base_url).__name__,
            type(raw_model).__name__,
        )
        return None

    base_url = raw_base_url.strip()
    model = raw_model.strip()

    if not base_url or not model:
        logger.warning("build_curator_llm: base_url y model son obligatorios")
        return None

    # Campos opcionales — conversión defensiva
    raw_provider = cfg.get("provider", "")
    provider = str(raw_provider).strip() if isinstance(raw_provider, str) else ""

    raw_api_key = cfg.get("api_key", "")
    api_key = raw_api_key.strip() if isinstance(raw_api_key, str) else ""

    # max_tokens: solo válido si es int > 0
    raw_mt = cfg.get("max_tokens")
    max_tokens = (
        raw_mt
        if isinstance(raw_mt, int) and raw_mt > 0
        else settings.CURATOR_LLM_MAX_TOKENS
    )

    # params: solo dict; cualquier otro tipo se descarta silenciosamente
    raw_params = cfg.get("params")
    params = raw_params if isinstance(raw_params, dict) else {}

    if provider == "ollama":
        return OllamaProvider(base_url, model, params=params)

    if provider == "openai":
        if not api_key:
            logger.warning(
                "build_curator_llm: api_key obligatoria para proveedor openai"
            )
            return None
        return OpenAICompatProvider(base_url, model, api_key, params=params)

    if provider == "anthropic":
        if not api_key:
            logger.warning(
                "build_curator_llm: api_key obligatoria para proveedor anthropic"
            )
            return None
        return AnthropicProvider(base_url, model, api_key, max_tokens, params=params)

    logger.warning("build_curator_llm: proveedor desconocido %r", provider)
    return None
