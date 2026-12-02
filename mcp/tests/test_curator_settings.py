"""Tests para curator/settings.py — resolve_curator_config.

Patrón de pool falso: pool.fetchrow retorna un dict (como hace asyncpg).
Sin Postgres real: las tres pruebas son unitarias y autocontenidas.
"""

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
    }
    pool = _make_pool(row_full)
    settings = _FakeSettings()

    cfg = await resolve_curator_config(pool, settings)

    assert cfg["provider"] == "anthropic"
    assert cfg["base_url"] == "https://api.anthropic.com"
    assert cfg["model"] == "claude-3-5-haiku-20241022"
    assert cfg["api_key"] == "sk-ant-secret"
    assert cfg["interval_minutes"] == 60

    # -- Fila BD con strings vacíos → cae a env --------------------------------
    row_empty = {
        "enabled": False,
        "interval_minutes": 120,
        "provider": "",
        "model": "",
        "base_url": "",
        "api_key": "",
    }
    pool2 = _make_pool(row_empty)
    settings2 = _FakeSettings(
        CURATOR_PROVIDER="openai",
        CURATOR_API_URL="https://api.openai.com",
        CURATOR_MODEL="gpt-4o-mini",
        CURATOR_API_KEY="sk-env-key",
    )

    cfg2 = await resolve_curator_config(pool2, settings2)

    assert cfg2["provider"] == "openai"
    assert cfg2["base_url"] == "https://api.openai.com"
    assert cfg2["model"] == "gpt-4o-mini"
    assert cfg2["api_key"] == "sk-env-key"


async def test_interval_nonpositive_falls_back():
    """interval_minutes <= 0 en BD usa el default del entorno."""
    from curator.settings import resolve_curator_config

    settings = _FakeSettings(CURATOR_INTERVAL_MINUTES=90)

    base_row = {
        "enabled": True,
        "provider": "ollama",
        "model": "llama3.2",
        "base_url": "http://localhost:11434",
        "api_key": "",
    }

    # interval_minutes = 0 → debe usar 90 (env)
    pool_zero = _make_pool({**base_row, "interval_minutes": 0})
    cfg_zero = await resolve_curator_config(pool_zero, settings)
    assert cfg_zero["interval_minutes"] == 90

    # interval_minutes = -1 → debe usar 90 (env)
    pool_neg = _make_pool({**base_row, "interval_minutes": -1})
    cfg_neg = await resolve_curator_config(pool_neg, settings)
    assert cfg_neg["interval_minutes"] == 90
