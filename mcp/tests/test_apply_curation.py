"""Tests for PostgresVaultFS.apply_curation (atomic curation applicator).

Unit tests: fake asyncpg pool — no live Postgres required.
Integration test: requires DATABASE_URL env pointing to a Postgres with the
    test schema applied. Run with:
        DATABASE_URL=postgresql://postgres:postgres@localhost:5434/supavault_test \
        uv run pytest tests/test_apply_curation.py -v  (from mcp/)
"""

import os
from unittest.mock import AsyncMock, MagicMock

import pytest

from vaultfs.postgres import PostgresVaultFS


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_PROPOSAL_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_DOC_ID = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
_KB_ID = "cccccccc-cccc-cccc-cccc-cccccccccccc"
_USER_ID = "dddddddd-dddd-dddd-dddd-dddddddddddd"
_DECIDER_ID = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"

_APPROVED_PROPOSAL = {
    "id": _PROPOSAL_ID,
    "document_id": _DOC_ID,
    "kb_id": _KB_ID,
    "proposed_content": "New improved content",
    "base_version": 5,
    "decided_by": _DECIDER_ID,
    "status": "approved",
}

_MATCHING_DOC = {
    "content": "Old content",
    "version": 5,
    "knowledge_base_id": _KB_ID,
    "path": "/wiki/page.md",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_pool(fetchrow_returns: list):
    """Return (pool, conn) mock with conn.fetchrow iterating fetchrow_returns."""
    conn = AsyncMock()
    conn.fetchrow = AsyncMock(side_effect=fetchrow_returns)
    conn.execute = AsyncMock()
    tx_cm = MagicMock()
    tx_cm.__aenter__ = AsyncMock(return_value=None)
    tx_cm.__aexit__ = AsyncMock(return_value=False)
    conn.transaction = MagicMock(return_value=tx_cm)
    acquire_cm = MagicMock()
    acquire_cm.__aenter__ = AsyncMock(return_value=conn)
    acquire_cm.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=acquire_cm)
    pool.execute = AsyncMock()
    return pool, conn


def _svc(monkeypatch, pool):
    svc = PostgresVaultFS(_USER_ID)
    monkeypatch.setattr("vaultfs.postgres.get_pool", AsyncMock(return_value=pool))
    svc._store_chunks = AsyncMock()
    return svc


# ---------------------------------------------------------------------------
# Unit tests — no live Postgres
# ---------------------------------------------------------------------------


async def test_apply_not_found(monkeypatch):
    """Proposal id does not exist in curation_proposals → not_found."""
    pool, conn = _build_pool([None])
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": False, "reason": "not_found"}
    executed = " ".join(c.args[0] for c in conn.execute.call_args_list)
    assert "INSERT INTO document_history" not in executed
    assert "UPDATE documents" not in executed


async def test_apply_rejects_non_approved(monkeypatch):
    """Proposal exists but is not approved (e.g. pending) → not_approved, nothing written."""
    pending_proposal = {**_APPROVED_PROPOSAL, "status": "pending"}
    pool, conn = _build_pool([pending_proposal])
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": False, "reason": "not_approved"}
    executed = " ".join(c.args[0] for c in conn.execute.call_args_list)
    assert "INSERT INTO document_history" not in executed
    assert "UPDATE documents" not in executed


async def test_apply_kb_mismatch(monkeypatch):
    """Document belongs to a different KB than the proposal → kb_mismatch, nothing written.

    Codex finding: kb_id FKs on curation_proposals and documents are independent;
    apply_curation must verify they match, not rely on the DB to do it.
    """
    different_kb_doc = {**_MATCHING_DOC, "knowledge_base_id": "other-kb-id"}
    pool, conn = _build_pool([_APPROVED_PROPOSAL, different_kb_doc])
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": False, "reason": "kb_mismatch"}
    executed = " ".join(c.args[0] for c in conn.execute.call_args_list)
    assert "INSERT INTO document_history" not in executed
    assert "UPDATE documents" not in executed


async def test_apply_stale_when_version_changed(monkeypatch):
    """Document version ≠ proposal.base_version → stale, proposal marked stale, document untouched.

    CAS guard: the page was edited between proposal generation and approval.
    """
    newer_doc = {**_MATCHING_DOC, "version": 6}  # base_version in proposal is 5
    pool, conn = _build_pool([_APPROVED_PROPOSAL, newer_doc])
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": False, "reason": "stale"}
    executed = " ".join(c.args[0] for c in conn.execute.call_args_list)
    assert "stale" in executed
    assert "INSERT INTO document_history" not in executed
    # Document must NOT be modified when stale
    assert "version = version + 1" not in executed


async def test_apply_applies_and_snapshots_history(monkeypatch):
    """Happy path: history is snapshotted, document updated, proposal marked applied."""
    pool, conn = _build_pool([_APPROVED_PROPOSAL, _MATCHING_DOC])
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": True, "status": "applied"}
    executed = [c.args[0] for c in conn.execute.call_args_list]
    assert any("INSERT INTO document_history" in s for s in executed)
    assert any("version = version + 1" in s for s in executed)
    # curator must be recorded as editor
    assert any("last_edited_via" in s and "curator" in s for s in executed)
    assert any("status = 'applied'" in s for s in executed)


async def test_apply_uses_for_update_on_both_rows(monkeypatch):
    """Both SELECT statements must use FOR UPDATE to prevent concurrent modification."""
    pool, conn = _build_pool([_APPROVED_PROPOSAL, _MATCHING_DOC])
    svc = _svc(monkeypatch, pool)
    await svc.apply_curation(_PROPOSAL_ID)
    sqls = [c.args[0] for c in conn.fetchrow.call_args_list]
    assert all("FOR UPDATE" in s for s in sqls)


async def test_apply_stores_chunks_after_success(monkeypatch):
    """_store_chunks is called with proposed_content outside the transaction (best-effort)."""
    pool, conn = _build_pool([_APPROVED_PROPOSAL, _MATCHING_DOC])
    svc = _svc(monkeypatch, pool)
    await svc.apply_curation(_PROPOSAL_ID)
    svc._store_chunks.assert_called_once()
    # proposed_content must be in the call args
    call_args = svc._store_chunks.call_args
    assert _APPROVED_PROPOSAL["proposed_content"] in call_args.args


async def test_apply_does_not_store_chunks_on_stale(monkeypatch):
    """_store_chunks must NOT be called when the proposal is stale."""
    newer_doc = {**_MATCHING_DOC, "version": 6}
    pool, conn = _build_pool([_APPROVED_PROPOSAL, newer_doc])
    svc = _svc(monkeypatch, pool)
    await svc.apply_curation(_PROPOSAL_ID)
    svc._store_chunks.assert_not_called()


# ---------------------------------------------------------------------------
# Integration test (requires live Postgres via DATABASE_URL)
# ---------------------------------------------------------------------------

_DB_URL = os.environ.get("DATABASE_URL", "")


@pytest.mark.skipif(
    not _DB_URL,
    reason=(
        "Requires DATABASE_URL pointing to a live Postgres with the test schema. "
        "Export DATABASE_URL=postgresql://postgres:postgres@localhost:5434/supavault_test"
    ),
)
async def test_integration_apply_curation_snapshots_history(monkeypatch):
    """apply_curation writes document_history with the previous content and version,
    increments documents.version, and marks the proposal applied — against a real DB.

    Fixtures are committed so apply_curation (which opens its own connection) can see
    them. Cleanup DELETEs are issued in a finally block.
    """
    import importlib.util
    from pathlib import Path

    import asyncpg

    pool = await asyncpg.create_pool(_DB_URL, min_size=1, max_size=3)

    # Apply migrations so schema is current.
    _run_py = (
        Path(__file__).resolve().parent.parent.parent
        / "api"
        / "db"
        / "migrations"
        / "run.py"
    )
    _spec = importlib.util.spec_from_file_location("_api_mig_run_apply_cur", _run_py)
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    await _mod.run_migrations(_DB_URL)

    # Monkeypatch both import paths for get_pool so all callers (apply_curation,
    # _store_chunks, service_execute, scoped_execute) use the test pool.
    import db as _db_mod

    monkeypatch.setattr("vaultfs.postgres.get_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr(_db_mod, "get_pool", AsyncMock(return_value=pool))

    user_id = kb_id = doc_id = proposal_id = None
    try:
        # ----- Create fixtures (committed so apply_curation connection can see them) -----
        async with pool.acquire() as conn:
            user_id = await conn.fetchval(
                "INSERT INTO users (email, password_hash, display_name, role) "
                "VALUES ('apply_cur_int@test.local', '', 'IntTest', 'editor') RETURNING id"
            )
            kb_id = await conn.fetchval(
                "INSERT INTO knowledge_bases (name, slug, user_id) "
                "VALUES ('apply-cur-kb', 'apply-cur-kb-int', $1) RETURNING id",
                user_id,
            )
            doc_id = await conn.fetchval(
                "INSERT INTO documents "
                "(filename, file_type, title, path, content, knowledge_base_id, user_id, status, version) "
                "VALUES ('page.md','note','Page','/wiki/page.md','Original body',$1,$2,'ready',3) "
                "RETURNING id",
                kb_id,
                user_id,
            )
            proposal_id = await conn.fetchval(
                "INSERT INTO curation_proposals "
                "(kb_id, document_id, status, proposed_content, hunks, rationale, category, "
                "base_version, provider, model, prompt_version, decided_by) "
                "VALUES ($1,$2,'approved','Updated body','[]'::jsonb,'test','dedup',3,"
                "'ollama','llama3','v1',$3) "
                "RETURNING id",
                kb_id,
                doc_id,
                user_id,
            )

        # ----- Execute apply_curation -----
        svc = PostgresVaultFS(str(user_id))
        svc._store_chunks = AsyncMock()  # skip chunk regen; focus on atomic transaction

        result = await svc.apply_curation(str(proposal_id))

        # ----- Assertions -----
        assert result == {"ok": True, "status": "applied"}, (
            f"Unexpected result: {result}"
        )

        async with pool.acquire() as conn:
            history = await conn.fetchrow(
                "SELECT content, version FROM document_history WHERE document_id = $1",
                doc_id,
            )
            assert history is not None, "document_history row must have been created"
            assert history["content"] == "Original body"
            assert history["version"] == 3

            new_version = await conn.fetchval(
                "SELECT version FROM documents WHERE id = $1", doc_id
            )
            assert new_version == 4, f"Expected version 4, got {new_version}"

            status = await conn.fetchval(
                "SELECT status FROM curation_proposals WHERE id = $1", proposal_id
            )
            assert status == "applied"

    finally:
        async with pool.acquire() as conn:
            if doc_id:
                await conn.execute(
                    "DELETE FROM document_history WHERE document_id = $1", doc_id
                )
                await conn.execute(
                    "DELETE FROM curation_proposals WHERE document_id = $1", doc_id
                )
                await conn.execute("DELETE FROM documents WHERE id = $1", doc_id)
            if kb_id:
                await conn.execute("DELETE FROM knowledge_bases WHERE id = $1", kb_id)
            if user_id:
                await conn.execute("DELETE FROM users WHERE id = $1", user_id)
        await pool.close()
