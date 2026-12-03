"""Tests para curator/settings.py — resolve_curator_config.

Patrón de pool falso: pool.fetchrow retorna un dict (como hace asyncpg).
Sin Postgres real: todas las pruebas son unitarias y autocontenidas.
"""

import pytest
from dataclasses import dataclass
from unittest.mock import AsyncMock


# ---------------------------------------------------------------------------
# FakeSettings — simula mcp/config.py::Settings
# ---------------------------------------------------------------------------


@dataclass
class _FakeSettings:
    CURATOR_ENABLED: bool = False
    CURATOR_PROVIDER: str = "ollama"
    CURATOR_API_URL: str = "http://localhost:11434"
    CURATOR_MODEL: str = "llama3.2"
    CURATOR_API_KEY: str = ""
    CURATOR_INTERVAL_MINUTES: int = 120
    CURATOR_LLM_MAX_TOKENS: int = 4096


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_pool(row) -> AsyncMock:
    """Pool falso cuyo fetchrow devuelve `row`."""
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=row)
    return pool


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_resolve_prefers_db_then_env():
    """Valores presentes en BD ganan; vacíos caen a env."""
    from curator.settings import resolve_curator_config

    # -- Fila BD con todos los campos rellenos → BD gana ----------------------
    row_full = {
        "enabled": True,
        "interval_minutes": 60,
        "provider": "anthropic",
        "model": "claude-3-5-haiku-20241022",
        "base_url": "https://api.anthropic.com",
        "api_key": "sk-ant-secret",
        "params": None,
    }
    settings = _FakeSettings()
    cfg = await resolve_curator_config(_make_pool(row_full), settings)

    assert cfg["provider"] == "anthropic"
    assert cfg["base_url"] == "https://api.anthropic.com"
    assert cfg["model"] == "claude-3-5-haiku-20241022"
    assert cfg["api_key"] == "sk-ant-secret"
    assert cfg["interval_minutes"] == 60
    # max_tokens siempre de env, nunca de BD
    assert cfg["max_tokens"] == settings.CURATOR_LLM_MAX_TOKENS

    # -- Fila BD con strings vacíos → cae a env --------------------------------
    row_empty = {
        "enabled": False,
        "interval_minutes": 120,
        "provider": "",
        "model": "",
        "base_url": "",
        "api_key": "",
        "params": None,
    }
    settings2 = _FakeSettings(
        CURATOR_PROVIDER="openai",
        CURATOR_API_URL="https://api.openai.com",
        CURATOR_MODEL="gpt-4o-mini",
        CURATOR_API_KEY="sk-env-key",
    )
    cfg2 = await resolve_curator_config(_make_pool(row_empty), settings2)

    assert cfg2["provider"] == "openai"
    assert cfg2["base_url"] == "https://api.openai.com"
    assert cfg2["model"] == "gpt-4o-mini"
    assert cfg2["api_key"] == "sk-env-key"


async def test_enabled_db_false_wins_over_env_true():
    """BD enabled=False gana aunque settings.CURATOR_ENABLED sea True (BD manda)."""
    from curator.settings import resolve_curator_config

    row = {
        "enabled": False,
        "interval_minutes": 60,
        "provider": "ollama",
        "model": "llama3.2",
        "base_url": "http://localhost:11434",
        "api_key": "",
        "params": None,
    }
    # env tiene enabled=True, pero BD tiene False → BD gana
    settings = _FakeSettings(CURATOR_ENABLED=True)
    cfg = await resolve_curator_config(_make_pool(row), settings)

    assert cfg["enabled"] is False


async def test_interval_nonpositive_falls_back():
    """interval_minutes <= 0 o NULL en BD usa el default del entorno."""
    from curator.settings import resolve_curator_config

    settings = _FakeSettings(CURATOR_INTERVAL_MINUTES=90)

    base_row = {
        "enabled": True,
        "provider": "ollama",
        "model": "llama3.2",
        "base_url": "http://localhost:11434",
        "api_key": "",
        "params": None,
    }

    # interval_minutes = 0 → debe usar 90 (env)
    cfg_zero = await resolve_curator_config(
        _make_pool({**base_row, "interval_minutes": 0}), settings
    )
    assert cfg_zero["interval_minutes"] == 90

    # interval_minutes = -1 → debe usar 90 (env)
    cfg_neg = await resolve_curator_config(
        _make_pool({**base_row, "interval_minutes": -1}), settings
    )
    assert cfg_neg["interval_minutes"] == 90

    # interval_minutes = None (columna NULL en BD) → debe usar 90 (env)
    cfg_null = await resolve_curator_config(
        _make_pool({**base_row, "interval_minutes": None}), settings
    )
    assert cfg_null["interval_minutes"] == 90


async def test_interval_env_nonpositive_raises():
    """Si env también tiene interval_minutes <= 0 → ValueError fail-closed."""
    from curator.settings import resolve_curator_config

    settings = _FakeSettings(CURATOR_INTERVAL_MINUTES=0)

    row = {
        "enabled": True,
        "interval_minutes": 0,  # BD también inválido → cae a env → env también 0 → error
        "provider": "ollama",
        "model": "llama3.2",
        "base_url": "http://localhost:11434",
        "api_key": "",
        "params": None,
    }
    with pytest.raises(ValueError, match="CURATOR_INTERVAL_MINUTES"):
        await resolve_curator_config(_make_pool(row), settings)


async def test_params_decoded_from_db():
    """params se decodifica de jsonb (str) y el default es {} si None o vacío."""
    from curator.settings import resolve_curator_config

    base = {
        "enabled": True,
        "interval_minutes": 60,
        "provider": "anthropic",
        "model": "claude-3-5-haiku-20241022",
        "base_url": "https://api.anthropic.com",
        "api_key": "sk-ant-secret",
    }
    settings = _FakeSettings()

    # asyncpg devuelve jsonb como str → debe decodificar con json.loads
    row_str = {**base, "params": '{"temperature": 0.7, "max_tokens": 1024}'}
    cfg = await resolve_curator_config(_make_pool(row_str), settings)
    assert cfg["params"] == {"temperature": 0.7, "max_tokens": 1024}

    # params None → default {}
    row_none = {**base, "params": None}
    cfg_none = await resolve_curator_config(_make_pool(row_none), settings)
    assert cfg_none["params"] == {}

    # params cadena vacía → default {}
    row_empty_str = {**base, "params": ""}
    cfg_empty = await resolve_curator_config(_make_pool(row_empty_str), settings)
    assert cfg_empty["params"] == {}

    # asyncpg ya decodificó jsonb a dict (configuración codec) → pasa tal cual
    row_dict = {**base, "params": {"temperature": 0.5}}
    cfg_dict = await resolve_curator_config(_make_pool(row_dict), settings)
    assert cfg_dict["params"] == {"temperature": 0.5}


async def test_params_corrupted_json_falls_back_to_empty():
    """JSON corrupto en BD no impide arrancar el curador; params cae a {}."""
    from curator.settings import resolve_curator_config

    row = {
        "enabled": True,
        "interval_minutes": 60,
        "provider": "ollama",
        "model": "llama3.2",
        "base_url": "http://localhost:11434",
        "api_key": "",
        "params": '{"temperature": 0.7, "max_tok',  # JSON truncado/corrupto
    }
    cfg = await resolve_curator_config(_make_pool(row), _FakeSettings())
    assert cfg["params"] == {}
