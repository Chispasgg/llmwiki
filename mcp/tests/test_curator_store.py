"""Tests para mcp/curator/store.py — CuratorProposalStore.

Unit tests: fake asyncpg pool (AsyncMock) — no Postgres real requerido.

Patrón de pool falso igual al de tests/test_curation_store.py (api):
  pool = AsyncMock(); pool.execute.return_value = "UPDATE 1"
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock

from curator.store import CuratorProposalStore


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _pool(execute_value: str = "UPDATE 1") -> AsyncMock:
    """Pool falso mínimo para tests de set_last_run."""
    pool = AsyncMock()
    pool.execute.return_value = execute_value
    return pool


# ---------------------------------------------------------------------------
# set_last_run
# ---------------------------------------------------------------------------


async def test_set_last_run_updates_singleton():
    """set_last_run sella el momento de la última pasada del curador.

    Debe emitir un UPDATE sobre curator_settings filtrando por id = true
    (la fila singleton) y pasar el timestamp como parámetro.
    """
    pool = AsyncMock()
    pool.execute.return_value = "UPDATE 1"
    store = CuratorProposalStore(pool)
    ts = datetime(2026, 12, 4, 9, 0, 0, tzinfo=timezone.utc)
    await store.set_last_run(ts)
    sql, *args = pool.execute.call_args.args
    assert "curator_settings" in sql
    assert "last_run_at" in sql
    assert "id = true" in sql
    assert args == [ts]
