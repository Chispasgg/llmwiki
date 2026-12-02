"""Tests for api/routes/curation.py (T-011).

Handlers are tested at the function level — no TestClient, no Postgres required.
Pool and request are mocked; user_id is injected directly (bypassing Depends).

Pattern follows tests/test_images_endpoint.py and tests/unit/test_superadmin_chat.py.

Access-control strategy:
- For editor+ endpoints, pool.fetchrow.side_effect controls the call sequence:
    1. get_proposal (if applicable) — returns proposal row
    2. _is_superadmin — returns None (not superadmin) or {"role": "superadmin"}
    3. KB access check — returns None (no access) or {"id": kb_id}
    4. set_status / set_watermark — returns updated row or via execute
- For superadmin endpoints, require_superadmin dep is tested separately;
  handler is called with _sa already resolved (dep bypassed).
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from fastapi import HTTPException

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_PROPOSAL_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_KB_ID = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
_DOC_ID = "cccccccc-cccc-cccc-cccc-cccccccccccc"
_USER_ID = "dddddddd-dddd-dddd-dddd-dddddddddddd"
_TS = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_pool(*fetchrow_returns, execute_return="INSERT 1"):
    """Return an AsyncMock pool with fetchrow.side_effect set to fetchrow_returns."""
    pool = AsyncMock()
    pool.fetchrow.side_effect = list(fetchrow_returns)
    pool.execute.return_value = execute_return
    pool.fetch.return_value = []
    return pool


def _make_request(pool) -> MagicMock:
    req = MagicMock()
    req.app.state.pool = pool
    return req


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
        "base_version": 1,
        "provider": "ollama",
        "model": "llama3.1",
        "prompt_version": "abc123",
        "created_at": _TS,
        "decided_at": None,
        "decided_by": None,
    }
    row.update(overrides)
    return row


def _kb_row():
    return {"id": _KB_ID}


def _proposal_updated_row(status: str):
    return {"id": _PROPOSAL_ID, "status": status}


# ---------------------------------------------------------------------------
# approve_proposal — 403 when no editor+ access
# ---------------------------------------------------------------------------


async def test_approve_requires_editor_plus():
    """approve_proposal raises 403 when user has no editor+ access to the KB.

    fetchrow sequence:
      1. get_proposal → returns proposal (exists)
      2. _is_superadmin → None (regular user)
      3. KB access check → None (no editor share)
    """
    pool = _make_pool(
        _proposal_row(),  # 1. get_proposal
        None,  # 2. _is_superadmin → not superadmin
        None,  # 3. KB access check → no editor access
    )
    request = _make_request(pool)

    from routes.curation import approve_proposal

    with pytest.raises(HTTPException) as exc_info:
        await approve_proposal(
            proposal_id=UUID(_PROPOSAL_ID),
            request=request,
            user_id=_USER_ID,
        )

    assert exc_info.value.status_code == 403
    # set_status must NOT have been called (only 3 fetchrow calls)
    assert pool.fetchrow.call_count == 3


# ---------------------------------------------------------------------------
# approve_proposal — success (editor access, marks approved)
# ---------------------------------------------------------------------------


async def test_approve_sets_status_approved():
    """approve_proposal marks status 'approved' and returns the id when user has editor+.

    fetchrow sequence:
      1. get_proposal → returns proposal row
      2. _is_superadmin → None (regular user with editor share)
      3. KB access check → returns kb row (has access)
      4. set_status UPDATE RETURNING → returns {"id": PROPOSAL_ID}
    """
    pool = _make_pool(
        _proposal_row(),  # 1. get_proposal
        None,  # 2. _is_superadmin → not superadmin
        _kb_row(),  # 3. KB access check → access granted
        {"id": _PROPOSAL_ID},  # 4. set_status UPDATE RETURNING
    )
    request = _make_request(pool)

    from routes.curation import approve_proposal

    result = await approve_proposal(
        proposal_id=UUID(_PROPOSAL_ID),
        request=request,
        user_id=_USER_ID,
    )

    assert result["status"] == "approved"
    assert result["id"] == _PROPOSAL_ID


# ---------------------------------------------------------------------------
# reject_proposal — success (editor access, marks rejected)
# ---------------------------------------------------------------------------


async def test_reject_sets_status_rejected():
    """reject_proposal marks status 'rejected' when user has editor+.

    fetchrow sequence:
      1. get_proposal → returns proposal row
      2. _is_superadmin → None (regular user)
      3. KB access check → returns kb row
      4. set_status UPDATE RETURNING → returns {"id": PROPOSAL_ID}
    """
    pool = _make_pool(
        _proposal_row(),  # 1. get_proposal
        None,  # 2. _is_superadmin → not superadmin
        _kb_row(),  # 3. KB access check → access granted
        {"id": _PROPOSAL_ID},  # 4. set_status UPDATE RETURNING
    )
    request = _make_request(pool)

    from routes.curation import reject_proposal

    result = await reject_proposal(
        proposal_id=UUID(_PROPOSAL_ID),
        request=request,
        user_id=_USER_ID,
    )

    assert result["status"] == "rejected"
    assert result["id"] == _PROPOSAL_ID


# ---------------------------------------------------------------------------
# GET /v1/curator/settings — require_superadmin dep raises 403 for non-SA
# ---------------------------------------------------------------------------


async def test_settings_requires_superadmin():
    """require_superadmin dep raises 403 for a non-superadmin user.

    This tests the FastAPI dependency that guards the settings endpoints.
    """
    pool = AsyncMock()
    # fetchrow for role check → "editor" role (not superadmin)
    pool.fetchrow.return_value = {"role": "editor", "is_active": True}

    request = MagicMock()
    request.app.state.pool = pool
    auth_provider = AsyncMock()
    auth_provider.get_current_user = AsyncMock(return_value=_USER_ID)
    request.app.state.auth_provider = auth_provider

    from deps import require_superadmin

    with pytest.raises(HTTPException) as exc_info:
        await require_superadmin(request)

    assert exc_info.value.status_code == 403


# ---------------------------------------------------------------------------
# GET /v1/curator/settings — api_key never returned to client
# ---------------------------------------------------------------------------


async def test_settings_does_not_expose_api_key():
    """get_curator_settings strips api_key from the response dict.

    The handler is called directly with _sa already resolved (dep bypassed).
    """
    pool = AsyncMock()
    pool.fetchrow.return_value = {
        "enabled": True,
        "interval_minutes": 120,
        "provider": "ollama",
        "model": "llama3.1",
        "base_url": "http://localhost:11434",
        "api_key": "super-secret",  # must NOT appear in response
        "updated_at": _TS,
        "updated_by": None,
    }
    request = _make_request(pool)

    from routes.curation import get_curator_settings

    result = await get_curator_settings(_sa=_USER_ID, request=request)

    assert "api_key" not in result, "api_key must never be exposed to the client"


# ---------------------------------------------------------------------------
# POST /v1/kb/{kb_id}/curate-backlog — sets watermark to epoch
# ---------------------------------------------------------------------------


async def test_curate_backlog_sets_watermark_to_epoch():
    """curate_backlog calls set_watermark with datetime(1970,1,1,utc).

    fetchrow sequence:
      1. _is_superadmin → None (regular user with editor access)
      2. KB access check → returns kb row
    pool.execute is called by set_watermark (UPSERT).
    """
    pool = _make_pool(
        None,  # 1. _is_superadmin → not superadmin
        _kb_row(),  # 2. KB access check → access granted
    )
    request = _make_request(pool)

    from routes.curation import curate_backlog

    result = await curate_backlog(
        kb_id=UUID(_KB_ID),
        request=request,
        user_id=_USER_ID,
    )

    assert result["queued"] is True
    assert result["kb_id"] == _KB_ID

    # Verify epoch datetime was passed
    pool.execute.assert_called_once()
    execute_args = pool.execute.call_args[0]
    # Second positional arg is kb_id, third is the timestamp
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    assert execute_args[2] == epoch, (
        f"reset_watermark should use epoch {epoch!r}, got {execute_args[2]!r}"
    )


# ---------------------------------------------------------------------------
# POST /v1/kb/{kb_id}/curate-backlog — bypasses GREATEST so epoch always wins
# ---------------------------------------------------------------------------


async def test_curate_backlog_bypasses_greatest():
    """curate_backlog uses reset_watermark (no GREATEST) so epoch always wins.

    If set_watermark (GREATEST) were used, a watermark already set to now()
    would not retrocede to epoch — the backlog would not be re-processed.

    Verifies the SQL executed does NOT contain GREATEST.

    fetchrow sequence:
      1. _is_superadmin → None (regular user with editor access)
      2. KB access check → returns kb row
    """
    pool = _make_pool(
        None,  # 1. _is_superadmin → not superadmin
        _kb_row(),  # 2. KB access check → access granted
    )
    request = _make_request(pool)

    from routes.curation import curate_backlog

    await curate_backlog(
        kb_id=UUID(_KB_ID),
        request=request,
        user_id=_USER_ID,
    )

    pool.execute.assert_called_once()
    execute_sql = pool.execute.call_args[0][0]
    assert "GREATEST" not in execute_sql, (
        "curate_backlog must use reset_watermark (no GREATEST) so epoch always wins; "
        f"got SQL: {execute_sql!r}"
    )
