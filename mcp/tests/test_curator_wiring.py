"""Tests for _run_curator_iteration in server_main.py (T-010).

Tests the per-iteration logic of the curator loop without exercising
the while/sleep infrastructure:
  (a) enabled=False → run_curation_pass/run_apply_pass not called
  (b) resolve_curator_config raises ValueError → captured, returns fallback
  (c) enabled=True → run_curation_pass called per KB, run_apply_pass called once
  (d) build_curator_llm returns None → passes skipped (graceful degradation)

The function _run_curator_iteration is extracted from _curator_loop specifically
to allow these behaviors to be tested without mocking asyncio.sleep or the
infinite while loop.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from server_main import _run_curator_iteration

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_KB_ID_1 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_KB_ID_2 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
_USER_ID_1 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
_USER_ID_2 = "dddddddd-dddd-dddd-dddd-dddddddddddd"

_KB_1 = {"id": _KB_ID_1, "user_id": _USER_ID_1, "slug": "kb-one"}
_KB_2 = {"id": _KB_ID_2, "user_id": _USER_ID_2, "slug": "kb-two"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_pool(kbs: list | None = None):
    """Fake asyncpg pool: pool.fetch returns the given KB rows."""
    pool = MagicMock()
    pool.fetch = AsyncMock(return_value=kbs or [])
    return pool


def _make_settings(interval: int = 120, prompt_dir: str = "config/curator"):
    s = MagicMock()
    s.CURATOR_INTERVAL_MINUTES = interval
    s.CURATOR_PROMPT_DIR = prompt_dir
    return s


def _make_cfg(enabled: bool = True, interval: int = 60) -> dict:
    return {
        "enabled": enabled,
        "provider": "ollama",
        "base_url": "http://localhost:11434",
        "model": "llama3",
        "api_key": "",
        "max_tokens": 4096,
        "interval_minutes": interval,
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_disabled_does_not_call_passes():
    """(a) enabled=False → generation and apply passes are never called."""
    pool = _make_pool(kbs=[_KB_1])
    cfg = _make_cfg(enabled=False, interval=30)

    with (
        patch("server_main.resolve_curator_config", new=AsyncMock(return_value=cfg)),
        patch("server_main.run_curation_pass") as mock_gen,
        patch("server_main.run_apply_pass") as mock_apply,
    ):
        interval = await _run_curator_iteration(pool, _make_settings())

    mock_gen.assert_not_called()
    mock_apply.assert_not_called()
    assert interval == 30 * 60


async def test_value_error_in_config_does_not_crash():
    """(b) resolve_curator_config raises ValueError → captured, returns fallback interval."""
    pool = _make_pool()
    app_settings = _make_settings(interval=90)

    with (
        patch(
            "server_main.resolve_curator_config",
            new=AsyncMock(
                side_effect=ValueError("CURATOR_INTERVAL_MINUTES inválido: 0")
            ),
        ),
        patch("server_main.run_curation_pass") as mock_gen,
        patch("server_main.run_apply_pass") as mock_apply,
    ):
        interval = await _run_curator_iteration(pool, app_settings)

    mock_gen.assert_not_called()
    mock_apply.assert_not_called()
    # Fallback: settings.CURATOR_INTERVAL_MINUTES * 60 (at least 1 min)
    assert interval == 90 * 60


async def test_enabled_calls_passes_per_kb():
    """(c) enabled=True → run_curation_pass called once per KB, run_apply_pass once."""
    pool = _make_pool(kbs=[_KB_1, _KB_2])
    cfg = _make_cfg(enabled=True, interval=60)
    fake_llm = MagicMock()
    fake_store = MagicMock()

    with (
        patch("server_main.resolve_curator_config", new=AsyncMock(return_value=cfg)),
        patch("server_main.build_curator_llm", return_value=fake_llm),
        patch("server_main.CuratorProposalStore", return_value=fake_store),
        patch("server_main.run_curation_pass", new=AsyncMock()) as mock_gen,
        patch("server_main.run_apply_pass", new=AsyncMock()) as mock_apply,
    ):
        interval = await _run_curator_iteration(pool, _make_settings())

    assert mock_gen.call_count == 2  # one per KB row
    mock_apply.assert_called_once()
    assert interval == 60 * 60


async def test_llm_none_skips_passes():
    """(d) build_curator_llm returns None → passes are skipped (graceful degradation)."""
    pool = _make_pool(kbs=[_KB_1])
    cfg = _make_cfg(enabled=True, interval=60)

    with (
        patch("server_main.resolve_curator_config", new=AsyncMock(return_value=cfg)),
        patch("server_main.build_curator_llm", return_value=None),
        patch("server_main.run_curation_pass") as mock_gen,
        patch("server_main.run_apply_pass") as mock_apply,
    ):
        interval = await _run_curator_iteration(pool, _make_settings())

    mock_gen.assert_not_called()
    mock_apply.assert_not_called()
    assert interval == 60 * 60


# ---------------------------------------------------------------------------
# T2 — Sellar last_run_at al final de una pasada ejecutada
# ---------------------------------------------------------------------------


async def test_iteration_stamps_last_run_when_enabled():
    """Tras una pasada ejecutada (habilitado + LLM disponible), set_last_run se llama exactamente una vez."""
    pool = _make_pool(kbs=[_KB_1])
    cfg = _make_cfg(enabled=True, interval=60)
    fake_llm = MagicMock()
    fake_store = MagicMock()
    fake_store.set_last_run = AsyncMock()

    with (
        patch("server_main.resolve_curator_config", new=AsyncMock(return_value=cfg)),
        patch("server_main.build_curator_llm", return_value=fake_llm),
        patch("server_main.CuratorProposalStore", return_value=fake_store),
        patch("server_main.run_curation_pass", new=AsyncMock()),
        patch("server_main.run_apply_pass", new=AsyncMock()),
    ):
        interval = await _run_curator_iteration(pool, _make_settings())

    fake_store.set_last_run.assert_called_once()
    assert interval == 60 * 60


async def test_iteration_does_not_stamp_when_disabled():
    """Con enabled=False, set_last_run no se llama (la función retorna antes de crear el store)."""
    pool = _make_pool(kbs=[_KB_1])
    cfg = _make_cfg(enabled=False, interval=30)
    fake_store = MagicMock()
    fake_store.set_last_run = AsyncMock()

    with (
        patch("server_main.resolve_curator_config", new=AsyncMock(return_value=cfg)),
        patch("server_main.CuratorProposalStore", return_value=fake_store),
    ):
        interval = await _run_curator_iteration(pool, _make_settings())

    fake_store.set_last_run.assert_not_called()
    assert interval == 30 * 60


async def test_iteration_stamp_failure_does_not_crash():
    """Un fallo en set_last_run no propaga: la iteración devuelve el intervalo esperado."""
    pool = _make_pool(kbs=[_KB_1])
    cfg = _make_cfg(enabled=True, interval=45)
    fake_llm = MagicMock()
    fake_store = MagicMock()
    fake_store.set_last_run = AsyncMock(side_effect=Exception("db error"))

    with (
        patch("server_main.resolve_curator_config", new=AsyncMock(return_value=cfg)),
        patch("server_main.build_curator_llm", return_value=fake_llm),
        patch("server_main.CuratorProposalStore", return_value=fake_store),
        patch("server_main.run_curation_pass", new=AsyncMock()),
        patch("server_main.run_apply_pass", new=AsyncMock()),
    ):
        interval = await _run_curator_iteration(pool, _make_settings())

    assert interval == 45 * 60
