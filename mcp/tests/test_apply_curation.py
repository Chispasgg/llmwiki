"""Tests for PostgresVaultFS.apply_curation (atomic curation applicator).

Unit tests: fake asyncpg pool — no live Postgres required.
Integration test: requires DATABASE_URL env pointing to a Postgres with the
    test schema applied. Run with:
        DATABASE_URL=postgresql://postgres:postgres@localhost:5434/supavault_test \
        uv run pytest tests/test_apply_curation.py -v  (from mcp/)

Lock-order contract (rework ciclo 1):
    Documents are locked BEFORE curation_proposals to match the ON DELETE CASCADE
    order (deleting a document cascades to its proposals). Inverse order risks
    deadlock. The pre-check reads the proposal without a lock just to obtain the
    document_id and do an early exit on obvious failures; the actual locking
    happens inside the transaction in document→proposal order.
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

# Pre-check row: minimal columns fetched without a lock before opening the transaction.
_PRE_CHECK_APPROVED = {
    "document_id": _DOC_ID,
    "status": "approved",
}

# Full proposal row as returned by the locked SELECT inside the transaction.
_APPROVED_PROPOSAL_LOCKED = {
    "id": _PROPOSAL_ID,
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
    "archived": False,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_pool(pool_fetchrow_return, conn_fetchrow_returns: list):
    """Return (pool, conn) mock.

    pool.fetchrow handles the pre-read (no lock, before the transaction).
    conn.fetchrow iterates conn_fetchrow_returns for the locked reads inside
    the transaction (document first, then proposal).
    """
    conn = AsyncMock()
    conn.fetchrow = AsyncMock(side_effect=conn_fetchrow_returns)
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
    pool.fetchrow = AsyncMock(return_value=pool_fetchrow_return)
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
    """Proposal id does not exist → not_found (detected in the pre-check, no transaction)."""
    pool, conn = _build_pool(None, [])
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": False, "reason": "not_found"}
    # No transaction was opened, so conn.execute is never called.
    assert conn.execute.call_count == 0


async def test_apply_rejects_non_approved(monkeypatch):
    """Proposal exists but is not approved → not_approved (pre-check, no transaction)."""
    pre_check_pending = {"document_id": _DOC_ID, "status": "pending"}
    pool, conn = _build_pool(pre_check_pending, [])
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": False, "reason": "not_approved"}
    assert conn.execute.call_count == 0


async def test_apply_rejects_if_status_changed_between_precheck_and_lock(monkeypatch):
    """If the proposal status changes from approved to something else between the
    pre-check (no lock) and the lock acquisition inside the transaction, the
    re-check under lock catches it and returns not_approved without writing."""
    already_applied = {**_APPROVED_PROPOSAL_LOCKED, "status": "applied"}
    pool, conn = _build_pool(_PRE_CHECK_APPROVED, [_MATCHING_DOC, already_applied])
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": False, "reason": "not_approved"}
    executed = " ".join(c.args[0] for c in conn.execute.call_args_list)
    assert "INSERT INTO document_history" not in executed
    assert "UPDATE documents" not in executed


async def test_apply_kb_mismatch(monkeypatch):
    """Document belongs to a different KB than the proposal → kb_mismatch, nothing written.

    Codex finding: kb_id FKs on curation_proposals and documents are independent
    paths — the DB does not enforce their equality.
    """
    different_kb_doc = {**_MATCHING_DOC, "knowledge_base_id": "other-kb-id"}
    pool, conn = _build_pool(
        _PRE_CHECK_APPROVED, [different_kb_doc, _APPROVED_PROPOSAL_LOCKED]
    )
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
    pool, conn = _build_pool(
        _PRE_CHECK_APPROVED, [newer_doc, _APPROVED_PROPOSAL_LOCKED]
    )
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": False, "reason": "stale"}
    executed = " ".join(c.args[0] for c in conn.execute.call_args_list)
    assert "stale" in executed
    assert "INSERT INTO document_history" not in executed
    # Document must NOT be modified when stale.
    assert "version = version + 1" not in executed


async def test_apply_applies_and_snapshots_history(monkeypatch):
    """Happy path (wiki page, content changed): history snapshotted, document updated,
    proposal marked applied."""
    pool, conn = _build_pool(
        _PRE_CHECK_APPROVED, [_MATCHING_DOC, _APPROVED_PROPOSAL_LOCKED]
    )
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": True, "status": "applied"}
    executed = [c.args[0] for c in conn.execute.call_args_list]
    assert any("INSERT INTO document_history" in s for s in executed)
    assert any("version = version + 1" in s for s in executed)
    # curator must be recorded as editor
    assert any("last_edited_via" in s and "curator" in s for s in executed)
    assert any("status = 'applied'" in s for s in executed)


async def test_apply_document_locked_before_proposal(monkeypatch):
    """Documents must be locked BEFORE curation_proposals to match the ON DELETE CASCADE
    order: deleting a document cascades to its proposals (document→proposal). The inverse
    order (proposal→document) risks deadlock with concurrent physical deletes."""
    pool, conn = _build_pool(
        _PRE_CHECK_APPROVED, [_MATCHING_DOC, _APPROVED_PROPOSAL_LOCKED]
    )
    svc = _svc(monkeypatch, pool)
    await svc.apply_curation(_PROPOSAL_ID)
    sqls = [c.args[0] for c in conn.fetchrow.call_args_list]
    assert len(sqls) == 2, f"Expected 2 locked SELECTs, got {len(sqls)}"
    # document locked first
    assert "documents" in sqls[0] and "FOR UPDATE" in sqls[0]
    # proposal locked second
    assert "curation_proposals" in sqls[1] and "FOR UPDATE" in sqls[1]


async def test_apply_stores_chunks_after_success(monkeypatch):
    """_store_chunks is called with proposed_content outside the transaction (best-effort)."""
    pool, conn = _build_pool(
        _PRE_CHECK_APPROVED, [_MATCHING_DOC, _APPROVED_PROPOSAL_LOCKED]
    )
    svc = _svc(monkeypatch, pool)
    await svc.apply_curation(_PROPOSAL_ID)
    svc._store_chunks.assert_called_once()
    call_args = svc._store_chunks.call_args
    assert _APPROVED_PROPOSAL_LOCKED["proposed_content"] in call_args.args


async def test_apply_does_not_store_chunks_on_stale(monkeypatch):
    """_store_chunks must NOT be called when the proposal is stale."""
    newer_doc = {**_MATCHING_DOC, "version": 6}
    pool, conn = _build_pool(
        _PRE_CHECK_APPROVED, [newer_doc, _APPROVED_PROPOSAL_LOCKED]
    )
    svc = _svc(monkeypatch, pool)
    await svc.apply_curation(_PROPOSAL_ID)
    svc._store_chunks.assert_not_called()


async def test_apply_non_wiki_does_not_snapshot_history(monkeypatch):
    """History is NOT written for non-wiki paths — consistent with update_document /
    apply_str_replace. The document update still happens."""
    non_wiki_doc = {**_MATCHING_DOC, "path": "/notes/page.md"}
    pool, conn = _build_pool(
        _PRE_CHECK_APPROVED, [non_wiki_doc, _APPROVED_PROPOSAL_LOCKED]
    )
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": True, "status": "applied"}
    executed = " ".join(c.args[0] for c in conn.execute.call_args_list)
    assert "INSERT INTO document_history" not in executed
    assert "version = version + 1" in executed  # document IS still updated


async def test_apply_archived_doc_returns_archived(monkeypatch):
    """Document was archived after the proposal was generated → archived, proposal → stale.

    Archiving does not bump ``version``, so the CAS guard cannot detect it. An
    explicit check after locking the document is the only reliable safeguard.
    The proposal is marked stale so it exits the approved queue permanently;
    without this it would be re-selected every apply pass forever.
    """
    archived_doc = {**_MATCHING_DOC, "archived": True}
    # Only the document lock is taken; proposal is never locked under FOR UPDATE (early return).
    pool, conn = _build_pool(_PRE_CHECK_APPROVED, [archived_doc])
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": False, "reason": "archived"}
    executed = " ".join(c.args[0] for c in conn.execute.call_args_list)
    # Document and history must NOT be touched.
    assert "INSERT INTO document_history" not in executed
    assert "version = version + 1" not in executed
    # Proposal must be marked stale to exit the approved queue.
    assert "stale" in executed


async def test_apply_kb_mismatch_marks_stale(monkeypatch):
    """KB mismatch (proposal.kb_id ≠ document.knowledge_base_id) → proposal → stale.

    Without stale marking the proposal stays in the approved queue and is
    re-attempted on every apply pass.
    """
    different_kb_doc = {**_MATCHING_DOC, "knowledge_base_id": "other-kb-id"}
    pool, conn = _build_pool(
        _PRE_CHECK_APPROVED, [different_kb_doc, _APPROVED_PROPOSAL_LOCKED]
    )
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": False, "reason": "kb_mismatch"}
    executed = " ".join(c.args[0] for c in conn.execute.call_args_list)
    assert "stale" in executed
    assert "INSERT INTO document_history" not in executed


async def test_apply_missing_doc_marks_stale(monkeypatch):
    """Document physically deleted after proposal was generated → proposal → stale.

    Without stale marking the proposal stays in the approved queue forever
    (it passes the pre-check since the proposal still exists, but the locked
    SELECT finds no row).
    """
    # conn.fetchrow returns None for the locked document SELECT.
    pool, conn = _build_pool(_PRE_CHECK_APPROVED, [None])
    svc = _svc(monkeypatch, pool)
    result = await svc.apply_curation(_PROPOSAL_ID)
    assert result == {"ok": False, "reason": "not_found"}
    executed = " ".join(c.args[0] for c in conn.execute.call_args_list)
    assert "stale" in executed
    assert "INSERT INTO document_history" not in executed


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

    Fixtures are committed so apply_curation (which opens its own connections) can
    see them. Cleanup DELETEs are issued in a finally block.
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
        # ----- Create fixtures (committed so apply_curation connections can see them) -----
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
