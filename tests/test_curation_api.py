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


# ---------------------------------------------------------------------------
# GET /v1/curator/providers — requires superadmin
# ---------------------------------------------------------------------------


async def test_get_providers_requires_superadmin():
    """GET /v1/curator/providers raises 403 for non-superadmin users.

    The endpoint uses the same require_superadmin dep as settings endpoints.
    Tested at dep level (consistent with test_settings_requires_superadmin).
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
# GET /v1/curator/providers — returns catalog
# ---------------------------------------------------------------------------


async def test_get_providers_returns_catalog():
    """GET /v1/curator/providers returns the provider catalog with all providers.

    load_catalog is patched so the test does not depend on CWD or the YAML file.
    The route must pass the catalog dict straight through to the caller.
    """
    from unittest.mock import patch

    fake_catalog = {
        "providers": {
            "ollama": {"label": "Ollama (local)", "needs_api_key": False},
            "openai": {"label": "OpenAI", "needs_api_key": True},
            "anthropic": {"label": "Anthropic", "needs_api_key": True},
        }
    }

    with patch("routes.curation.load_catalog", return_value=fake_catalog):
        from routes.curation import get_providers

        result = await get_providers(_sa=_USER_ID)

    assert "providers" in result, "Response must have a 'providers' key"
    assert "ollama" in result["providers"], "Catalog must include 'ollama' provider"


# ---------------------------------------------------------------------------
# GET /v1/curator/settings — includes params field
# ---------------------------------------------------------------------------


async def test_get_settings_includes_params():
    """GET /v1/curator/settings includes the params field when it has values.

    CuratorSettingsOut must expose params (new field); api_key must remain hidden.
    """
    pool = AsyncMock()
    pool.fetchrow.return_value = {
        "enabled": True,
        "interval_minutes": 120,
        "provider": "openai",
        "model": "gpt-4",
        "base_url": "https://api.openai.com",
        "api_key": "must-not-appear",
        "updated_at": _TS,
        "updated_by": None,
        "params": {"temperature": 0.3},
    }
    request = _make_request(pool)

    from routes.curation import get_curator_settings

    result = await get_curator_settings(_sa=_USER_ID, request=request)

    assert "params" in result, "Response must include 'params' field"
    assert result["params"] == {"temperature": 0.3}
    assert "api_key" not in result, "api_key must never be exposed"


# ---------------------------------------------------------------------------
# PUT /v1/curator/settings — params persisted and returned
# ---------------------------------------------------------------------------


async def test_put_settings_persists_params():
    """PUT /v1/curator/settings stores params and GET reflects them in the response.

    validate_params is patched to isolate the route logic from the YAML file.
    The test verifies that (a) validate_params is called, and (b) its result
    is forwarded to update_settings and appears in the response.
    """
    from unittest.mock import patch

    expected_params = {"temperature": 0.3}
    settings_row = {
        "enabled": True,
        "interval_minutes": 120,
        "provider": "openai",
        "model": "gpt-4",
        "base_url": "https://api.openai.com",
        "api_key": None,
        "updated_at": _TS,
        "updated_by": _USER_ID,
        "params": expected_params,
    }

    with (
        patch("routes.curation.CurationStore") as MockStore,
        patch(
            "routes.curation.validate_params", return_value=expected_params
        ) as mock_vp,
    ):
        mock_store = AsyncMock()
        MockStore.return_value = mock_store
        # First call: get current settings (before update — for provider/params resolution)
        # Second call: get settings for response (after update)
        mock_store.get_settings = AsyncMock(side_effect=[settings_row, settings_row])
        mock_store.update_settings = AsyncMock()

        pool = AsyncMock()
        request = _make_request(pool)

        from routes.curation import update_curator_settings, CuratorSettingsIn

        body = CuratorSettingsIn(provider="openai", params={"temperature": 0.3})
        result = await update_curator_settings(body=body, _sa=_USER_ID, request=request)

    # validate_params must be called with the effective provider and params from body
    mock_vp.assert_called_once_with("openai", {"temperature": 0.3})

    # update_settings must receive the validated params
    update_kwargs = mock_store.update_settings.call_args.kwargs
    assert update_kwargs.get("params") == expected_params, (
        f"update_settings must receive validated params, got {update_kwargs!r}"
    )
    assert "params" in result, "Response must include 'params' field"
    assert result["params"] == expected_params


# ---------------------------------------------------------------------------
# PUT /v1/curator/settings — provider switch re-validates stale params (clamp)
# ---------------------------------------------------------------------------


async def test_provider_switch_revalidates_stale_params():
    """PUT that changes provider re-validates stored params from the previous provider.

    openai temperature=1.5 is within openai range [0.0, 2.0].
    Switching to anthropic (max 1.0) without resending params must clamp to 1.0.
    This guards against stale params causing silent bad behaviour at runtime.

    validate_params is patched so the test does not depend on the YAML file.
    What we verify here is the route logic: it must call validate_params with the
    *effective* provider (anthropic) and the *stored* params (temperature=1.5),
    then forward the result — not the original stale value — to update_settings.
    """
    from unittest.mock import patch

    # Stored after first PUT: openai with temperature=1.5 (valid for openai)
    current_settings = {
        "enabled": True,
        "interval_minutes": 120,
        "provider": "openai",
        "model": "gpt-4",
        "base_url": "https://api.openai.com",
        "api_key": None,
        "updated_at": _TS,
        "updated_by": None,
        "params": {"temperature": 1.5},
    }
    # validate_params("anthropic", {"temperature": 1.5}) returns clamped value
    clamped_params = {"temperature": 1.0}
    after_settings = {
        **current_settings,
        "provider": "anthropic",
        "params": clamped_params,
    }

    with (
        patch("routes.curation.CurationStore") as MockStore,
        patch(
            "routes.curation.validate_params", return_value=clamped_params
        ) as mock_vp,
    ):
        mock_store = AsyncMock()
        MockStore.return_value = mock_store
        # First get_settings: current row (to resolve provider/params)
        # Second get_settings: row after update (for response)
        mock_store.get_settings = AsyncMock(
            side_effect=[current_settings, after_settings]
        )
        mock_store.update_settings = AsyncMock()

        pool = AsyncMock()
        request = _make_request(pool)

        from routes.curation import update_curator_settings, CuratorSettingsIn

        # Switch to anthropic without sending params
        body = CuratorSettingsIn(provider="anthropic")
        await update_curator_settings(body=body, _sa=_USER_ID, request=request)

    # validate_params must be called with the NEW provider and the STORED (stale) params
    mock_vp.assert_called_once_with("anthropic", {"temperature": 1.5})

    # update_settings must receive the clamped params, not the stale originals
    call_kwargs = mock_store.update_settings.call_args.kwargs
    assert call_kwargs.get("provider") == "anthropic"
    assert call_kwargs.get("params") == clamped_params, (
        f"update_settings must receive clamped params {clamped_params!r}, "
        f"got {call_kwargs.get('params')!r}"
    )


# ---------------------------------------------------------------------------
# PUT /v1/curator/settings — api_key="" must NOT overwrite the stored key
# ---------------------------------------------------------------------------


async def test_put_settings_empty_api_key_not_forwarded():
    """PUT with api_key="" must NOT include api_key in update_settings kwargs.

    An HTML form serializes an empty text field as "", which is not None.
    The old filter (v is not None) would let api_key="" through, overwriting
    the stored key with an empty string and causing a silent 401 on the next
    curator run. The fix treats "" on api_key as "no change".

    Two variants:
      (a) api_key absent from body (None)  → not forwarded
      (b) api_key="" (blank form field)    → not forwarded
    """
    from unittest.mock import patch

    settings_row = {
        "enabled": True,
        "interval_minutes": 120,
        "provider": "openai",
        "model": "gpt-4",
        "base_url": "https://api.openai.com",
        "api_key": "stored-secret",
        "updated_at": _TS,
        "updated_by": None,
        "params": {},
    }

    for api_key_value, label in [(None, "absent"), ("", "blank string")]:
        with (
            patch("routes.curation.CurationStore") as MockStore,
            patch("routes.curation.validate_params", return_value={}),
        ):
            mock_store = AsyncMock()
            MockStore.return_value = mock_store
            mock_store.get_settings = AsyncMock(
                side_effect=[settings_row, settings_row]
            )
            mock_store.update_settings = AsyncMock()

            pool = AsyncMock()
            request = _make_request(pool)

            from routes.curation import update_curator_settings, CuratorSettingsIn

            body = CuratorSettingsIn(provider="openai", api_key=api_key_value)
            await update_curator_settings(body=body, _sa=_USER_ID, request=request)

        call_kwargs = mock_store.update_settings.call_args.kwargs
        assert "api_key" not in call_kwargs, (
            f"api_key ({label!r}) must NOT be forwarded to update_settings; "
            f"got kwargs={call_kwargs!r}"
        )


# ---------------------------------------------------------------------------
# POST /v1/curator/models — Ollama: returns name list, no auth headers
# ---------------------------------------------------------------------------

_OLLAMA_SCHEMA = {
    "auth": {"mode": "none"},
    "models_path": "/api/tags",
    "models_response": "models[].name",
}
_OPENAI_SCHEMA = {
    "auth": {"mode": "bearer"},
    "models_path": "/v1/models",
    "models_response": "data[].id",
}
_ANTHROPIC_SCHEMA = {
    "auth": {
        "mode": "x-api-key",
        "extra_headers": {"anthropic-version": "2023-06-01"},
    },
    "models_path": "/v1/models",
    "models_response": "data[].id",
}


async def test_list_models_ollama_returns_names_no_auth():
    """POST /v1/curator/models with Ollama returns model names and sends no auth headers.

    Ollama uses auth.mode=none so Authorization and x-api-key must be absent.
    Response {"models":[{"name":"llama3.2"}]} → {"models":["llama3.2"]}.
    """
    from unittest.mock import MagicMock, patch

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.is_success = True
    mock_response.json.return_value = {"models": [{"name": "llama3.2"}]}

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.get.return_value = mock_response

    pool = AsyncMock()
    request = _make_request(pool)

    with (
        patch("routes.curation.provider_schema", return_value=_OLLAMA_SCHEMA),
        patch("httpx.AsyncClient", return_value=mock_client),
    ):
        from routes.curation import ListModelsIn, list_provider_models

        result = await list_provider_models(
            body=ListModelsIn(provider="ollama", base_url="http://localhost:11434"),
            _sa=_USER_ID,
            request=request,
        )

    assert result["models"] == ["llama3.2"], (
        f"Expected ['llama3.2'], got {result['models']!r}"
    )

    # Verify no auth headers were sent (Ollama mode: none)
    headers = mock_client.get.call_args.kwargs.get("headers", {})
    assert "Authorization" not in headers, "Ollama must NOT send Authorization header"
    assert "x-api-key" not in headers, "Ollama must NOT send x-api-key header"


# ---------------------------------------------------------------------------
# POST /v1/curator/models — Anthropic: x-api-key + anthropic-version, NOT Bearer
# ---------------------------------------------------------------------------


async def test_list_models_anthropic_uses_x_api_key_header():
    """POST /v1/curator/models with Anthropic sends x-api-key + anthropic-version.

    Anthropic uses auth.mode=x-api-key with extra_headers.
    Must NOT use Authorization: Bearer.
    """
    from unittest.mock import patch

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.is_success = True
    mock_response.json.return_value = {"data": [{"id": "claude-3-5-sonnet-20241022"}]}

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.get.return_value = mock_response

    pool = AsyncMock()
    request = _make_request(pool)

    with (
        patch("routes.curation.provider_schema", return_value=_ANTHROPIC_SCHEMA),
        patch("httpx.AsyncClient", return_value=mock_client),
    ):
        from routes.curation import ListModelsIn, list_provider_models

        result = await list_provider_models(
            body=ListModelsIn(
                provider="anthropic",
                base_url="https://api.anthropic.com",
                api_key="ant-test-key",
            ),
            _sa=_USER_ID,
            request=request,
        )

    assert result["models"] == ["claude-3-5-sonnet-20241022"]

    headers = mock_client.get.call_args.kwargs.get("headers", {})
    assert headers.get("x-api-key") == "ant-test-key", (
        f"Anthropic must send x-api-key header; got headers={headers!r}"
    )
    assert headers.get("anthropic-version") == "2023-06-01", (
        f"Anthropic must send anthropic-version header; got headers={headers!r}"
    )
    assert "Authorization" not in headers, (
        "Anthropic must NOT send Authorization: Bearer header"
    )


# ---------------------------------------------------------------------------
# POST /v1/curator/models — OpenAI: Authorization: Bearer {key}
# ---------------------------------------------------------------------------


async def test_list_models_openai_uses_bearer_auth():
    """POST /v1/curator/models with OpenAI sends Authorization: Bearer {key}.

    OpenAI uses auth.mode=bearer. Must NOT send x-api-key.
    """
    from unittest.mock import patch

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.is_success = True
    mock_response.json.return_value = {"data": [{"id": "gpt-4"}]}

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.get.return_value = mock_response

    pool = AsyncMock()
    request = _make_request(pool)

    with (
        patch("routes.curation.provider_schema", return_value=_OPENAI_SCHEMA),
        patch("httpx.AsyncClient", return_value=mock_client),
    ):
        from routes.curation import ListModelsIn, list_provider_models

        result = await list_provider_models(
            body=ListModelsIn(
                provider="openai",
                base_url="https://api.openai.com",
                api_key="sk-test-key",
            ),
            _sa=_USER_ID,
            request=request,
        )

    assert result["models"] == ["gpt-4"]

    headers = mock_client.get.call_args.kwargs.get("headers", {})
    assert headers.get("Authorization") == "Bearer sk-test-key", (
        f"OpenAI must send Authorization: Bearer; got headers={headers!r}"
    )
    assert "x-api-key" not in headers, "OpenAI must NOT send x-api-key header"


# ---------------------------------------------------------------------------
# POST /v1/curator/models — provider 401, api_key must NOT appear in error body
# ---------------------------------------------------------------------------


async def test_list_models_provider_401_hides_api_key():
    """POST /v1/curator/models raises HTTP error on provider 401 without leaking api_key.

    The api_key passed in the body must never appear in the HTTPException detail,
    regardless of the provider error response.
    """
    from unittest.mock import patch

    mock_response = MagicMock()
    mock_response.status_code = 401
    mock_response.is_success = False

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.get.return_value = mock_response

    pool = AsyncMock()
    request = _make_request(pool)

    with (
        patch("routes.curation.provider_schema", return_value=_OPENAI_SCHEMA),
        patch("httpx.AsyncClient", return_value=mock_client),
    ):
        from routes.curation import ListModelsIn, list_provider_models

        with pytest.raises(HTTPException) as exc_info:
            await list_provider_models(
                body=ListModelsIn(
                    provider="openai",
                    base_url="https://api.openai.com",
                    api_key="super-secret-key",
                ),
                _sa=_USER_ID,
                request=request,
            )

    assert exc_info.value.status_code >= 400
    detail_str = str(exc_info.value.detail)
    assert "super-secret-key" not in detail_str, (
        f"api_key must NEVER appear in error detail; got: {detail_str!r}"
    )


# ---------------------------------------------------------------------------
# POST /v1/curator/models — requires superadmin (dep raises 403 for non-SA)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# POST /v1/curator/models — incomplete catalog entry raises 502, not 500
# ---------------------------------------------------------------------------


async def test_list_models_missing_catalog_fields_raises_502():
    """POST /v1/curator/models raises 502 when catalog entry lacks models_path/models_response.

    Guard against a KeyError/500 from an incomplete catalog entry.
    The error must be a controlled 502, not an unhandled traceback.
    """
    from unittest.mock import patch

    incomplete_schema = {
        "auth": {"mode": "none"},
        # models_path and models_response intentionally absent
    }
    pool = AsyncMock()
    request = _make_request(pool)

    with patch("routes.curation.provider_schema", return_value=incomplete_schema):
        from routes.curation import ListModelsIn, list_provider_models

        with pytest.raises(HTTPException) as exc_info:
            await list_provider_models(
                body=ListModelsIn(provider="ollama", base_url="http://localhost:11434"),
                _sa=_USER_ID,
                request=request,
            )

    assert exc_info.value.status_code == 502
    detail_str = str(exc_info.value.detail)
    assert "models_path" in detail_str or "models_response" in detail_str, (
        f"502 detail should mention missing field; got: {detail_str!r}"
    )


# ---------------------------------------------------------------------------
# GET /v1/curator/status — superadmin sees metrics
# ---------------------------------------------------------------------------


async def test_get_status_superadmin_ok():
    """GET /v1/curator/status returns last_run_at, reviewed_wikis, curated_wikis.

    CurationStore.get_status is patched; handler called with _sa already resolved
    (dep bypassed), following the same pattern as test_settings_does_not_expose_api_key.
    """
    from unittest.mock import patch

    status_data = {
        "last_run_at": _TS,
        "reviewed_wikis": 5,
        "curated_wikis": 2,
    }

    with patch("routes.curation.CurationStore") as MockStore:
        mock_store = AsyncMock()
        MockStore.return_value = mock_store
        mock_store.get_status = AsyncMock(return_value=status_data)

        pool = AsyncMock()
        request = _make_request(pool)

        from routes.curation import get_curator_status

        result = await get_curator_status(_sa=_USER_ID, request=request)

    assert result["last_run_at"] == _TS, (
        f"expected last_run_at={_TS!r}, got {result.get('last_run_at')!r}"
    )
    assert result["reviewed_wikis"] == 5, (
        f"expected reviewed_wikis=5, got {result.get('reviewed_wikis')!r}"
    )
    assert result["curated_wikis"] == 2, (
        f"expected curated_wikis=2, got {result.get('curated_wikis')!r}"
    )


# ---------------------------------------------------------------------------
# GET /v1/curator/status — 403 for non-superadmin
# ---------------------------------------------------------------------------


async def test_get_status_forbidden_for_non_superadmin():
    """GET /v1/curator/status raises 403 for non-superadmin users.

    Uses require_superadmin dep directly — the same dep that guards /settings
    and /providers. If the dep rejects non-SA users it rejects them here too.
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
# POST /v1/curator/models — requires superadmin (dep raises 403 for non-SA)
# ---------------------------------------------------------------------------


async def test_list_models_requires_superadmin():
    """POST /v1/curator/models is superadmin-only: dep raises 403 for non-SA users.

    Follows the same dep-level pattern as test_settings_requires_superadmin.
    """
    pool = AsyncMock()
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
