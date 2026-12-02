"""Tests for api/routes/curation.py (T-011).

Handlers are tested at the function level — no TestClient, no Postgres required.
Pool and request are mocked; user_id is injected directly (bypassing Depends).

Pattern follows tests/test_images_endpoint.py and tests/unit/test_superadmin_chat.py.

Access-control strategy:
- _require_kb_editor does a single fetchrow that returns {id, has_access}:
    None          → 404 (KB not found)
    has_access=False → 403 (KB exists, user lacks editor+)
    has_access=True  → allow
- fetchrow call order for editor+ endpoints:
    1. get_proposal (if applicable) — returns proposal row
    2. is_superadmin (from deps) — returns None (not SA) or {"role": "superadmin"}
    3. KB access check — returns _kb_row(has_access=True/False) or None
    4. set_status / watermark update — only if access granted
- For superadmin endpoints, require_superadmin dep is tested separately;
  handler is called with _sa already resolved (dep bypassed).
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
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


def _kb_row(has_access: bool = True):
    """Return a KB access row as _require_kb_editor's new single-query format.

    has_access=True  → editor+ access granted
    has_access=False → KB exists but user lacks editor+ access (→ 403)
    """
    return {"id": _KB_ID, "has_access": has_access}


# ---------------------------------------------------------------------------
# approve_proposal — 403 when no editor+ access
# ---------------------------------------------------------------------------


async def test_approve_requires_editor_plus():
    """approve_proposal raises 403 when KB exists but user has no editor+ access.

    fetchrow sequence:
      1. get_proposal → returns proposal (exists)
      2. is_superadmin → None (regular user)
      3. KB access check → {has_access: False} (KB exists, no editor share → 403)
    """
    pool = _make_pool(
        _proposal_row(),  # 1. get_proposal
        None,  # 2. is_superadmin → not superadmin
        _kb_row(has_access=False),  # 3. KB exists but no editor access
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
      2. is_superadmin → None (regular user with editor share)
      3. KB access check → {has_access: True} → access granted
      4. set_status UPDATE RETURNING → returns {"id": PROPOSAL_ID}
    """
    pool = _make_pool(
        _proposal_row(),  # 1. get_proposal
        None,  # 2. is_superadmin → not superadmin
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
      2. is_superadmin → None (regular user)
      3. KB access check → access granted
      4. set_status UPDATE RETURNING → returns {"id": PROPOSAL_ID}
    """
    pool = _make_pool(
        _proposal_row(),  # 1. get_proposal
        None,  # 2. is_superadmin → not superadmin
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
# curate_backlog — 403 when no editor+ access
# ---------------------------------------------------------------------------


async def test_curate_backlog_requires_editor_plus():
    """curate_backlog raises 403 when KB exists but user has no editor+ access.

    fetchrow sequence:
      1. is_superadmin → None (regular user)
      2. KB access check → {has_access: False} → 403
    """
    pool = _make_pool(
        None,  # 1. is_superadmin → not superadmin
        _kb_row(has_access=False),  # 2. KB exists but no editor access
    )
    request = _make_request(pool)

    from routes.curation import curate_backlog

    with pytest.raises(HTTPException) as exc_info:
        await curate_backlog(
            kb_id=UUID(_KB_ID),
            request=request,
            user_id=_USER_ID,
        )

    assert exc_info.value.status_code == 403


# ---------------------------------------------------------------------------
# list_kb_proposals — 403 when no editor+ access
# ---------------------------------------------------------------------------


async def test_list_proposals_requires_editor_plus():
    """list_kb_proposals raises 403 when KB exists but user has no editor+ access.

    fetchrow sequence:
      1. is_superadmin → None (regular user)
      2. KB access check → {has_access: False} → 403
    """
    pool = _make_pool(
        None,  # 1. is_superadmin → not superadmin
        _kb_row(has_access=False),  # 2. KB exists but no editor access
    )
    request = _make_request(pool)

    from routes.curation import list_kb_proposals

    with pytest.raises(HTTPException) as exc_info:
        await list_kb_proposals(
            kb_id=UUID(_KB_ID),
            request=request,
            user_id=_USER_ID,
        )

    assert exc_info.value.status_code == 403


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
# GET /v1/curator/settings — updated_by UUID object serialized to str
# ---------------------------------------------------------------------------


async def test_settings_updated_by_serialized_as_str():
    """get_curator_settings serializes updated_by UUID object to str.

    asyncpg returns UUID columns as uuid.UUID objects, not strings.
    Pydantic response_model validation would fail with a 500 if the handler
    returns a UUID object when the model expects str | None.
    The handler must cast before returning.
    """
    pool = AsyncMock()
    pool.fetchrow.return_value = {
        "enabled": True,
        "interval_minutes": 120,
        "provider": "ollama",
        "model": "llama3.1",
        "base_url": "http://localhost:11434",
        "api_key": None,
        "updated_at": _TS,
        "updated_by": UUID(_USER_ID),  # UUID object (as returned by asyncpg)
    }
    request = _make_request(pool)

    from routes.curation import get_curator_settings

    result = await get_curator_settings(_sa=_USER_ID, request=request)

    assert isinstance(result.get("updated_by"), str), (
        "updated_by must be serialized as str, not UUID object; "
        f"got {type(result.get('updated_by'))!r}"
    )
    assert result["updated_by"] == _USER_ID


# ---------------------------------------------------------------------------
# POST /v1/kb/{kb_id}/curate-backlog — sets watermark to epoch
# ---------------------------------------------------------------------------


async def test_curate_backlog_sets_watermark_to_epoch():
    """curate_backlog calls reset_watermark with datetime(1970,1,1,utc).

    fetchrow sequence:
      1. is_superadmin → None (regular user with editor access)
      2. KB access check → returns kb row
    pool.execute is called by reset_watermark (forced UPSERT).
    """
    pool = _make_pool(
        None,  # 1. is_superadmin → not superadmin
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

    # Verify epoch datetime was passed to reset_watermark
    pool.execute.assert_called_once()
    execute_args = pool.execute.call_args[0]
    # Second positional arg is kb_id, third is the timestamp
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    assert execute_args[2] == epoch, (
        f"reset_watermark should use epoch {epoch!r}, got {execute_args[2]!r}"
    )


# ---------------------------------------------------------------------------
# POST /v1/kb/{kb_id}/curate-backlog — behavioral: epoch always wins (no GREATEST)
# ---------------------------------------------------------------------------


async def test_curate_backlog_watermark_retrocedes_to_epoch():
    """curate_backlog retrocedes the watermark to epoch even when currently set to now().

    Patches CurationStore to verify reset_watermark (forced override) is called,
    not set_watermark (GREATEST), which would not retrocede a watermark
    already set to now(). This is a behavioral contract test.

    fetchrow sequence:
      1. is_superadmin → None (regular user with editor access)
      2. KB access check → returns kb row
    """
    pool = _make_pool(
        None,  # 1. is_superadmin → not superadmin
        _kb_row(),  # 2. KB access check → access granted
    )
    request = _make_request(pool)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

    with patch("routes.curation.CurationStore") as MockStore:
        mock_store = AsyncMock()
        MockStore.return_value = mock_store
        mock_store.reset_watermark = AsyncMock()
        mock_store.set_watermark = AsyncMock()

        from routes.curation import curate_backlog

        result = await curate_backlog(
            kb_id=UUID(_KB_ID),
            request=request,
            user_id=_USER_ID,
        )

    # reset_watermark (forced, no GREATEST) must be called with epoch
    mock_store.reset_watermark.assert_called_once_with(_KB_ID, epoch)
    # set_watermark (GREATEST) must NOT be called — it would not retrocede the watermark
    mock_store.set_watermark.assert_not_called()
    assert result["kb_id"] == _KB_ID
    assert result["queued"] is True


# ---------------------------------------------------------------------------
# PUT /v1/curator/settings — provider validation
# ---------------------------------------------------------------------------


def test_settings_provider_unknown_rejected_by_pydantic():
    """CuratorSettingsIn rejects provider values not in {ollama, openai, anthropic}.

    Pydantic raises ValidationError for unknown providers before the handler runs,
    which FastAPI translates to a 422 Unprocessable Entity.
    """
    from pydantic import ValidationError

    from routes.curation import CuratorSettingsIn

    with pytest.raises(ValidationError) as exc_info:
        CuratorSettingsIn(provider="openai_compat")

    errors = exc_info.value.errors()
    assert any(e["loc"] == ("provider",) for e in errors), (
        f"Expected validation error on 'provider', got: {errors}"
    )


def test_settings_provider_valid_values_accepted():
    """CuratorSettingsIn accepts all three valid providers without raising."""
    from routes.curation import CuratorSettingsIn

    for provider in ("ollama", "openai", "anthropic"):
        m = CuratorSettingsIn(provider=provider)
        assert m.provider == provider, f"Expected {provider!r}, got {m.provider!r}"

    # None is also valid (optional field)
    m = CuratorSettingsIn(provider=None)
    assert m.provider is None
