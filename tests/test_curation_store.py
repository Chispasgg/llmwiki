"""Tests for api/services/curation_store.py (CurationStore).

Unit tests use a fake asyncpg pool — no real Postgres required.

The integration test for the unique partial index requires a live Postgres
at the URL in DATABASE_URL (localhost:5434/supavault_test) and is skipped
when that server is unreachable. To run it:

    cd api && DATABASE_URL=postgresql://... uv run pytest ../tests/test_curation_store.py::test_unique_open_proposal_rejects_second_pending -v

Fake pool pattern: same approach as tests/unit/test_chat_config.py and
mcp/tests/test_apply_str_replace.py.  AsyncMock covers all asyncpg entry
points used by CurationStore (fetchrow, fetch, fetchval, execute).
"""

import json
import os
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from services.curation_store import CurationStore

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_PROPOSAL_ID = "11111111-1111-1111-1111-111111111111"
_DOC_ID = "22222222-2222-2222-2222-222222222222"
_KB_ID = "33333333-3333-3333-3333-333333333333"
_USER_ID = "44444444-4444-4444-4444-444444444444"
_TS = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _pool(
    fetchrow_values=None,
    fetch_value=None,
    fetchval_value=None,
    execute_value: str = "UPDATE 1",
):
    """Return a minimal fake asyncpg pool.

    fetchrow_values: a single value or a list for successive calls.
    """
    pool = AsyncMock()

    if isinstance(fetchrow_values, list):
        pool.fetchrow.side_effect = fetchrow_values
    else:
        pool.fetchrow.return_value = fetchrow_values

    pool.fetch.return_value = fetch_value if fetch_value is not None else []
    pool.fetchval.return_value = fetchval_value
    pool.execute.return_value = execute_value
    return pool


def _proposal_row(**overrides):
    row = {
        "id": _PROPOSAL_ID,
        "kb_id": _KB_ID,
        "document_id": _DOC_ID,
        "status": "pending",
        "proposed_content": "New content",
        "hunks": [],
        "rationale": "Duplicate section",
        "category": "dedup",
        "base_version": 3,
        "provider": "ollama",
        "model": "llama3.1",
        "prompt_version": "abc123",
        "created_at": _TS,
        "decided_at": None,
        "decided_by": None,
    }
    row.update(overrides)
    return row


def _settings_row(**overrides):
    row = {
        "enabled": False,
        "interval_minutes": 120,
        "provider": "ollama",
        "model": "",
        "base_url": "",
        "api_key": "",
        "updated_at": _TS,
        "updated_by": None,
        "params": "{}",
        "last_run_at": None,
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# insert_proposal
# ---------------------------------------------------------------------------


async def test_insert_proposal_returns_dict():
    """insert_proposal returns the row dict returned by RETURNING *."""
    row = _proposal_row()
    store = CurationStore(_pool(fetchrow_values=row))

    result = await store.insert_proposal(
        kb_id=_KB_ID,
        document_id=_DOC_ID,
        proposed_content="New content",
        hunks=[],
        rationale="Duplicate section",
        category="dedup",
        base_version=3,
        provider="ollama",
        model="llama3.1",
        prompt_version="abc123",
    )

    assert result["id"] == _PROPOSAL_ID
    assert result["status"] == "pending"


async def test_insert_proposal_uses_insert_sql():
    """insert_proposal issues an INSERT query."""
    store = CurationStore(_pool(fetchrow_values=_proposal_row()))

    await store.insert_proposal(
        kb_id=_KB_ID,
        document_id=_DOC_ID,
        proposed_content="x",
        hunks=[],
        rationale="r",
        category="dedup",
        base_version=1,
        provider="ollama",
        model="llama3",
        prompt_version="v1",
    )

    sql = store._pool.fetchrow.call_args[0][0]
    assert "INSERT INTO curation_proposals" in sql
    assert "RETURNING" in sql


# ---------------------------------------------------------------------------
# get_proposal
# ---------------------------------------------------------------------------


async def test_get_proposal_returns_none_when_not_found():
    store = CurationStore(_pool(fetchrow_values=None))
    result = await store.get_proposal(_PROPOSAL_ID)
    assert result is None


async def test_get_proposal_returns_dict_when_found():
    store = CurationStore(_pool(fetchrow_values=_proposal_row()))
    result = await store.get_proposal(_PROPOSAL_ID)
    assert result["id"] == _PROPOSAL_ID


async def test_get_proposal_normalizes_hunks_str_to_list():
    """asyncpg returns JSONB as str in some contexts; get_proposal must decode it."""
    row = _proposal_row(hunks='[{"old_text":"a","new_text":"b","category":"dedup"}]')
    store = CurationStore(_pool(fetchrow_values=row))
    result = await store.get_proposal(_PROPOSAL_ID)
    assert isinstance(result["hunks"], list)
    assert result["hunks"][0]["old_text"] == "a"


async def test_insert_proposal_normalizes_hunks_str_to_list():
    """insert_proposal also normalizes hunks if the DB returns them as str."""
    row = _proposal_row(hunks="[]")
    store = CurationStore(_pool(fetchrow_values=row))
    result = await store.insert_proposal(
        kb_id=_KB_ID,
        document_id=_DOC_ID,
        proposed_content="x",
        hunks=[],
        rationale="r",
        category="dedup",
        base_version=1,
        provider="ollama",
        model="llama3",
        prompt_version="v1",
    )
    assert isinstance(result["hunks"], list)


# ---------------------------------------------------------------------------
# list_pending
# ---------------------------------------------------------------------------


async def test_list_pending_returns_list_of_dicts():
    rows = [_proposal_row(), _proposal_row(id="55555555-5555-5555-5555-555555555555")]
    store = CurationStore(_pool(fetch_value=rows))
    result = await store.list_pending(_KB_ID)
    assert len(result) == 2
    assert result[0]["status"] == "pending"


async def test_list_pending_queries_by_kb_id():
    store = CurationStore(_pool(fetch_value=[]))
    await store.list_pending(_KB_ID)
    sql, arg = store._pool.fetch.call_args[0][0], store._pool.fetch.call_args[0][1]
    assert "curation_proposals" in sql
    assert arg == _KB_ID


async def test_list_pending_normalizes_hunks_str_to_list():
    """list_pending applies _decode_hunks so callers always receive a list.

    asyncpg may return JSONB columns as a JSON string rather than a decoded
    Python object. list_pending must normalize this, just as get_proposal does.
    """
    import json

    raw_hunks = json.dumps([{"op": "replace", "path": "/0"}])
    rows = [_proposal_row(hunks=raw_hunks)]
    store = CurationStore(_pool(fetch_value=rows))
    result = await store.list_pending(_KB_ID)
    assert isinstance(result[0]["hunks"], list), (
        f"Expected list, got {type(result[0]['hunks'])!r}"
    )
    assert result[0]["hunks"] == [{"op": "replace", "path": "/0"}]


# ---------------------------------------------------------------------------
# set_status — guard de estado
# ---------------------------------------------------------------------------


async def test_set_status_pending_guard():
    """set_status(id, 'applied') returns False when guard prevents update.

    'applied' transitions only from 'approved'. If the row is in any other
    state, the RETURNING clause returns nothing — fetchrow returns None —
    and set_status returns False.
    """
    store = CurationStore(_pool(fetchrow_values=None))

    affected = await store.set_status(_PROPOSAL_ID, "applied")

    assert affected is False
    # Guard must contain 'approved' (the only valid source for 'applied')
    sql = store._pool.fetchrow.call_args[0][0]
    assert "approved" in sql


async def test_set_status_returns_true_when_guard_allows():
    """set_status returns True when the guard clause matches."""
    store = CurationStore(_pool(fetchrow_values={"id": _PROPOSAL_ID}))
    # 'stale' can come from pending or approved; no decided_by needed
    affected = await store.set_status(_PROPOSAL_ID, "stale")
    assert affected is True


async def test_set_status_approved_guard_requires_pending():
    """Approving requires status = pending; guard contains only 'pending'."""
    store = CurationStore(_pool(fetchrow_values=None))
    await store.set_status(_PROPOSAL_ID, "approved", decided_by=_USER_ID)
    sql = store._pool.fetchrow.call_args[0][0]
    # Guard must be restrictive: only 'pending' in the WHERE
    assert "pending" in sql


async def test_set_status_includes_decided_by_when_provided():
    """decided_by is forwarded as a parameter when provided."""
    store = CurationStore(_pool(fetchrow_values={"id": _PROPOSAL_ID}))
    await store.set_status(_PROPOSAL_ID, "approved", decided_by=_USER_ID)
    args = store._pool.fetchrow.call_args[0]
    # _USER_ID must be in the positional args to the query
    assert _USER_ID in args


async def test_set_status_approved_raises_without_decided_by():
    """approved/rejected require decided_by; omitting it raises ValueError."""
    store = CurationStore(_pool(fetchrow_values={"id": _PROPOSAL_ID}))
    with pytest.raises(ValueError, match="decided_by"):
        await store.set_status(_PROPOSAL_ID, "approved")


async def test_set_status_rejected_raises_without_decided_by():
    store = CurationStore(_pool(fetchrow_values={"id": _PROPOSAL_ID}))
    with pytest.raises(ValueError, match="decided_by"):
        await store.set_status(_PROPOSAL_ID, "rejected")


async def test_set_status_stale_allows_no_decided_by():
    """Automatic transitions (stale, applied) do not require decided_by."""
    store = CurationStore(_pool(fetchrow_values={"id": _PROPOSAL_ID}))
    # Must not raise
    affected = await store.set_status(_PROPOSAL_ID, "stale")
    assert affected is True


async def test_set_status_applied_allows_no_decided_by():
    store = CurationStore(_pool(fetchrow_values={"id": _PROPOSAL_ID}))
    affected = await store.set_status(_PROPOSAL_ID, "applied")
    assert affected is True


# ---------------------------------------------------------------------------
# has_open_proposal
# ---------------------------------------------------------------------------


async def test_has_open_proposal_true_when_exists():
    store = CurationStore(_pool(fetchval_value=True))
    result = await store.has_open_proposal(_DOC_ID)
    assert result is True


async def test_has_open_proposal_false_when_not_exists():
    store = CurationStore(_pool(fetchval_value=None))
    result = await store.has_open_proposal(_DOC_ID)
    assert result is False


async def test_has_open_proposal_queries_open_statuses():
    store = CurationStore(_pool(fetchval_value=None))
    await store.has_open_proposal(_DOC_ID)
    sql = store._pool.fetchval.call_args[0][0]
    assert "pending" in sql
    assert "approved" in sql


# ---------------------------------------------------------------------------
# docs_changed_since
# ---------------------------------------------------------------------------


async def test_docs_changed_since_returns_list():
    rows = [
        {"id": _DOC_ID, "path": "/wiki/page.md", "updated_at": _TS, "version": 2},
    ]
    store = CurationStore(_pool(fetch_value=rows))
    result = await store.docs_changed_since(_KB_ID, _TS)
    assert len(result) == 1
    assert result[0]["id"] == _DOC_ID


async def test_docs_changed_since_uses_updated_at_filter():
    store = CurationStore(_pool(fetch_value=[]))
    await store.docs_changed_since(_KB_ID, _TS)
    sql = store._pool.fetch.call_args[0][0]
    assert "updated_at" in sql
    assert "knowledge_base_id" in sql


# ---------------------------------------------------------------------------
# get_watermark / set_watermark
# ---------------------------------------------------------------------------


async def test_get_watermark_returns_none_when_missing():
    store = CurationStore(_pool(fetchval_value=None))
    result = await store.get_watermark(_KB_ID)
    assert result is None


async def test_get_watermark_returns_datetime_when_set():
    store = CurationStore(_pool(fetchval_value=_TS))
    result = await store.get_watermark(_KB_ID)
    assert result == _TS


async def test_set_watermark_executes_upsert():
    """set_watermark issues an upsert, not a plain INSERT."""
    store = CurationStore(_pool())
    await store.set_watermark(_KB_ID, _TS)
    sql = store._pool.execute.call_args[0][0]
    assert "curation_watermark" in sql
    assert "ON CONFLICT" in sql


async def test_set_watermark_uses_greatest():
    """ON CONFLICT clause uses GREATEST to prevent watermark regression."""
    store = CurationStore(_pool())
    await store.set_watermark(_KB_ID, _TS)
    sql = store._pool.execute.call_args[0][0]
    assert "GREATEST" in sql


async def test_watermark_roundtrip():
    """set_watermark then get_watermark returns the same timestamp.

    Uses two separate fake pools to simulate write then read.
    """
    write_store = CurationStore(_pool())
    await write_store.set_watermark(_KB_ID, _TS)
    # Verify the upsert was called with the timestamp as a parameter
    args = write_store._pool.execute.call_args[0]
    assert _TS in args

    read_store = CurationStore(_pool(fetchval_value=_TS))
    result = await read_store.get_watermark(_KB_ID)
    assert result == _TS


# ---------------------------------------------------------------------------
# get_settings
# ---------------------------------------------------------------------------


async def test_get_settings_returns_none_when_no_row():
    store = CurationStore(_pool(fetchrow_values=None))
    result = await store.get_settings()
    assert result is None


async def test_get_settings_returns_dict():
    store = CurationStore(_pool(fetchrow_values=_settings_row()))
    result = await store.get_settings()
    assert result["interval_minutes"] == 120
    assert result["enabled"] is False
    assert "last_run_at" in result


async def test_get_settings_query_selects_last_run_at():
    """get_settings SELECT must include last_run_at so callers receive the field."""
    store = CurationStore(_pool(fetchrow_values=_settings_row()))
    await store.get_settings()
    sql = store._pool.fetchrow.call_args[0][0]
    assert "last_run_at" in sql


# ---------------------------------------------------------------------------
# update_settings
# ---------------------------------------------------------------------------


async def test_update_settings_executes_update():
    store = CurationStore(_pool())
    await store.update_settings(enabled=True, interval_minutes=60)
    assert store._pool.execute.called


async def test_update_settings_allowed_fields_in_sql():
    store = CurationStore(_pool())
    await store.update_settings(enabled=True, interval_minutes=60)
    sql = store._pool.execute.call_args[0][0]
    assert "enabled" in sql
    assert "interval_minutes" in sql
    assert "curator_settings" in sql


async def test_update_settings_ignores_unknown_fields():
    """Unknown kwargs must not appear in the generated SQL."""
    store = CurationStore(_pool())
    await store.update_settings(enabled=True, nonexistent_column="boom")
    sql = store._pool.execute.call_args[0][0]
    assert "nonexistent_column" not in sql


async def test_update_settings_no_op_when_no_allowed_fields():
    """If no allowed field is provided, no DB call is made."""
    store = CurationStore(_pool())
    await store.update_settings(nonexistent="x")
    assert not store._pool.execute.called


# ---------------------------------------------------------------------------
# params jsonb (Task 1: columna params en curator_settings)
# ---------------------------------------------------------------------------


async def test_get_settings_params_decoded_from_string():
    """get_settings decodes params from JSON string to dict (asyncpg returns jsonb as str)."""
    store = CurationStore(
        _pool(fetchrow_values=_settings_row(params='{"key": "value", "num": 42}'))
    )
    result = await store.get_settings()
    assert result["params"] == {"key": "value", "num": 42}
    assert isinstance(result["params"], dict)


async def test_get_settings_params_null_returns_empty_dict():
    """params NULL or empty string in DB is returned as empty dict, not None."""
    store = CurationStore(_pool(fetchrow_values=_settings_row(params=None)))
    result = await store.get_settings()
    assert result["params"] == {}

    store2 = CurationStore(_pool(fetchrow_values=_settings_row(params="")))
    result2 = await store2.get_settings()
    assert result2["params"] == {}


async def test_update_settings_params_uses_jsonb_cast():
    """update_settings serializes params with json.dumps and uses $N::jsonb placeholder."""
    store = CurationStore(_pool())
    await store.update_settings(params={"temperature": 0.5})

    store._pool.execute.assert_awaited_once()
    sql: str = store._pool.execute.call_args[0][0]
    serialized: str = store._pool.execute.call_args[0][1]

    assert "::jsonb" in sql, "params placeholder must include ::jsonb cast"
    assert serialized == json.dumps({"temperature": 0.5})


async def test_update_and_get_settings_roundtrips_params():
    """Full round-trip: update_settings writes params, get_settings reads it back as dict."""
    store = CurationStore(
        _pool(
            fetchrow_values=_settings_row(
                params='{"temperature": 0.3, "max_tokens": 2048}'
            )
        )
    )
    await store.update_settings(
        provider="openai", params={"temperature": 0.3, "max_tokens": 2048}
    )
    row = await store.get_settings()
    assert row["params"] == {"temperature": 0.3, "max_tokens": 2048}


async def test_update_settings_ignores_unknown_columns_but_accepts_params():
    """Unknown kwargs are ignored; params is an allowed field and must be accepted."""
    store = CurationStore(
        _pool(fetchrow_values=_settings_row(params='{"temperature": 0.1}'))
    )
    await store.update_settings(params={"temperature": 0.1}, no_such_col="x")
    row = await store.get_settings()
    assert row["params"] == {"temperature": 0.1}
    # no_such_col must not appear in the generated SQL
    sql: str = store._pool.execute.call_args[0][0]
    assert "no_such_col" not in sql


# ---------------------------------------------------------------------------
# get_status
# ---------------------------------------------------------------------------


async def test_get_status_returns_counts_and_last_run():
    """get_status returns last_run_at, reviewed_wikis and curated_wikis from the DB.

    reviewed_wikis counts rows in curation_watermark (one row per KB processed);
    curated_wikis counts distinct KBs in curation_proposals with status='applied'.
    Uses three successive fetchval calls; side_effect provides each return value.
    """
    pool = _pool()
    pool.fetchval.side_effect = [_TS, 3, 2]
    store = CurationStore(pool)

    result = await store.get_status()

    assert result == {"last_run_at": _TS, "reviewed_wikis": 3, "curated_wikis": 2}

    sqls = [call[0][0] for call in pool.fetchval.call_args_list]
    assert any("COUNT(DISTINCT kb_id)" in sql and "applied" in sql for sql in sqls), (
        "curated_wikis query must use COUNT(DISTINCT kb_id) with status='applied'"
    )
    assert any("curation_watermark" in sql for sql in sqls), (
        "reviewed_wikis query must read from curation_watermark"
    )


async def test_get_status_last_run_none():
    """get_status returns last_run_at=None and integer zeros when no data exists."""
    pool = _pool()
    pool.fetchval.side_effect = [None, 0, 0]
    store = CurationStore(pool)

    result = await store.get_status()

    assert result["last_run_at"] is None
    assert result["reviewed_wikis"] == 0
    assert isinstance(result["reviewed_wikis"], int)
    assert result["curated_wikis"] == 0
    assert isinstance(result["curated_wikis"], int)


# ---------------------------------------------------------------------------
# Integration: unique partial index (requires live Postgres via DATABASE_URL)
# ---------------------------------------------------------------------------

# Skip when DATABASE_URL is absent (no DB configured for this run).
# When DATABASE_URL is present we connect to whatever it points to, which
# avoids the race where the port is open but the env var is missing/wrong.
_DB_URL = os.environ.get("DATABASE_URL", "")


@pytest.mark.skipif(
    not _DB_URL,
    reason=(
        "Requires DATABASE_URL pointing to a live Postgres with the test schema. "
        "Export DATABASE_URL=postgresql://... and re-run."
    ),
)
async def test_unique_open_proposal_rejects_second_pending():
    """The partial unique index on (document_id) WHERE status IN ('pending','approved')
    prevents inserting a second open proposal for the same document.

    This test requires a real Postgres because only the DB engine enforces
    the index constraint — a fake pool cannot simulate it.
    """
    import importlib.util
    from pathlib import Path

    import asyncpg

    db_url = _DB_URL
    pool = await asyncpg.create_pool(db_url, min_size=1, max_size=2)

    # Apply migrations to ensure schema exists.
    # Use importlib to load run.py directly — avoids the 'db' module name
    # collision when MCP tests have already imported mcp/db into sys.modules.
    _run_py = Path(__file__).parent.parent / "api" / "db" / "migrations" / "run.py"
    _spec = importlib.util.spec_from_file_location("_api_migrations_run", _run_py)
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    await _mod.run_migrations(db_url)

    try:
        # Create minimal fixtures: user, kb, document
        async with pool.acquire() as conn:
            await conn.execute("BEGIN")
            try:
                user_id = await conn.fetchval(
                    "INSERT INTO users (email, password_hash, display_name, role) "
                    "VALUES ('curator_test@test.local', '', 'Curator Test', 'editor') "
                    "RETURNING id"
                )
                kb_id = await conn.fetchval(
                    "INSERT INTO knowledge_bases (name, slug, user_id) "
                    "VALUES ('test-kb', 'test-kb-unique', $1) RETURNING id",
                    user_id,
                )
                doc_id = await conn.fetchval(
                    "INSERT INTO documents "
                    "(filename, file_type, title, path, content, knowledge_base_id, user_id, status) "
                    "VALUES ('test.md', 'note', 'Test', '/wiki/test.md', 'body', $1, $2, 'ready') "
                    "RETURNING id",
                    kb_id,
                    user_id,
                )

                store = CurationStore(conn)

                # First proposal should succeed
                await store.insert_proposal(
                    kb_id=str(kb_id),
                    document_id=str(doc_id),
                    proposed_content="v1",
                    hunks=[],
                    rationale="r1",
                    category="dedup",
                    base_version=1,
                    provider="ollama",
                    model="llama3",
                    prompt_version="v1",
                )

                # Second proposal for the same document must fail
                with pytest.raises(asyncpg.UniqueViolationError):
                    await store.insert_proposal(
                        kb_id=str(kb_id),
                        document_id=str(doc_id),
                        proposed_content="v2",
                        hunks=[],
                        rationale="r2",
                        category="normalize",
                        base_version=1,
                        provider="ollama",
                        model="llama3",
                        prompt_version="v1",
                    )
            finally:
                await conn.execute("ROLLBACK")
    finally:
        await pool.close()
