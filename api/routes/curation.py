"""REST API routes for the curation proposals system (hosted mode only).

Endpoints:
  GET  /v1/kb/{kb_id}/proposals             — list pending proposals (editor+)
  GET  /v1/proposals/{proposal_id}          — proposal detail inc. diff (editor+ on the KB)
  POST /v1/proposals/{proposal_id}/approve  — approve → 'approved' (editor+)
  POST /v1/proposals/{proposal_id}/reject   — reject → 'rejected' (editor+)
  POST /v1/kb/{kb_id}/curate-backlog        — reset watermark to epoch (editor+)
  GET  /v1/curator/providers                — provider catalog (superadmin only)
  GET  /v1/curator/settings                 — read curator settings (superadmin only)
  GET  /v1/curator/status                   — curator operation metrics (superadmin only)
  PUT  /v1/curator/settings                 — update curator settings (superadmin only)
  POST /v1/curator/models                   — list available models for a provider (superadmin only)

Permission model (editor+) mirrors api/services/hosted.py:706,719-729 (verify_document):
  - KB owner
  - Superadmin
  - User with kb_shares.access_level = 'editor' on the KB
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from config import settings
from deps import get_user_id, is_superadmin, require_superadmin
from services.curator_catalog import load_catalog, provider_schema, validate_params
from services.curation_store import CurationStore

router = APIRouter(tags=["curation"])


# ── Pydantic models ──────────────────────────────────────────────────────────


class ProposalSummaryOut(BaseModel):
    """Lightweight proposal representation for list endpoints."""

    id: str
    document_id: str
    status: str
    category: str | None
    rationale: str | None
    created_at: datetime


class ProposalOut(BaseModel):
    """Full proposal detail including diff and provenance."""

    id: str
    document_id: str
    kb_id: str
    status: str
    proposed_content: str | None
    hunks: list
    rationale: str | None
    category: str | None
    base_version: int | None
    provider: str | None
    model: str | None
    prompt_version: str | None
    created_at: datetime
    decided_at: datetime | None
    decided_by: str | None


class ProvidersCatalogOut(BaseModel):
    """Response model for GET /v1/curator/providers.

    The 'providers' dict mirrors the structure of providers.yaml (minus secrets).
    """

    providers: dict


class CuratorSettingsOut(BaseModel):
    enabled: bool
    interval_minutes: int
    provider: str | None
    model: str | None
    base_url: str | None
    # api_key intentionally excluded — never sent to the client
    params: dict = Field(default_factory=dict, description="Provider tuning parameters")
    updated_at: datetime | None
    updated_by: str | None


class CuratorStatusOut(BaseModel):
    """Métricas de operación del curador (solo superadmin)."""

    last_run_at: datetime | None = Field(
        None,
        description="Momento en que terminó la última pasada real del curador; null si nunca ha corrido",
    )
    reviewed_wikis: int = Field(
        ..., description="KBs recorridas al menos una vez por el curador"
    )
    curated_wikis: int = Field(
        ..., description="KBs con al menos una propuesta aplicada"
    )


class CuratorSettingsIn(BaseModel):
    enabled: bool | None = Field(None, description="Enable/disable the curator loop")
    interval_minutes: int | None = Field(
        None, gt=0, description="Minutes between curation passes (default 120)"
    )
    provider: Literal["ollama", "openai", "anthropic"] | None = Field(
        None, description="LLM provider identifier (ollama, openai, anthropic)"
    )
    model: str | None = Field(None, description="LLM model name")
    base_url: str | None = Field(None, description="Provider base URL")
    api_key: str | None = Field(None, description="API key for the LLM provider")
    params: dict | None = Field(
        None,
        description="Provider-specific tuning parameters (temperature, max_tokens, etc.)",
    )


class ListModelsIn(BaseModel):
    provider: str = Field(
        description="Provider identifier (e.g. ollama, openai, anthropic)"
    )
    base_url: str = Field(description="Base URL for the provider API")
    api_key: str | None = Field(
        None, description="API key (overrides stored key if provided)"
    )


class ListModelsOut(BaseModel):
    models: list[str]


# ── Serialisation helpers ────────────────────────────────────────────────────


def _serialize_proposal(row: dict) -> dict:
    """Cast UUID fields returned by asyncpg to str for JSON serialisation."""
    result = dict(row)
    for field in ("id", "document_id", "kb_id", "decided_by"):
        if result.get(field) is not None:
            result[field] = str(result[field])
    return result


def _serialize_settings(row: dict) -> dict:
    """Strip api_key and cast updated_by UUID to str.

    asyncpg returns UUID columns as uuid.UUID objects; Pydantic requires str.
    api_key must never be exposed to the client.
    """
    result = dict(row)
    result.pop("api_key", None)
    if result.get("updated_by") is not None:
        result["updated_by"] = str(result["updated_by"])
    return result


# ── Permission helpers ───────────────────────────────────────────────────────


async def _require_kb_editor(
    pool: Any,
    kb_id: str,
    user_id: str,
    is_sa: bool,
) -> None:
    """Raise 404 if the KB does not exist, 403 if user is not editor+ on it.

    Editor+ = KB owner, superadmin, or kb_shares.access_level = 'editor'.
    SQL pattern mirrors api/services/hosted.py:706,719-729 (verify_document).

    Uses a single fetchrow query that returns {id, has_access} to distinguish
    "KB not found" (None → 404) from "user lacks access" (has_access=False → 403).
    Superadmins bypass the access check; only existence is verified.
    """
    if is_sa:
        row = await pool.fetchrow(
            "SELECT id FROM knowledge_bases WHERE id = $1::uuid",
            kb_id,
        )
        if not row:
            raise HTTPException(
                status_code=404,
                detail={"message": "Knowledge base not found"},
            )
        return

    row = await pool.fetchrow(
        "SELECT kb.id, "
        "(kb.user_id = $2::uuid "
        " OR EXISTS (SELECT 1 FROM kb_shares ks "
        "            WHERE ks.kb_id = kb.id AND ks.shared_with = $2::uuid "
        "            AND ks.access_level = 'editor')) AS has_access "
        "FROM knowledge_bases kb "
        "WHERE kb.id = $1::uuid",
        kb_id,
        user_id,
    )
    if not row:
        raise HTTPException(
            status_code=404,
            detail={"message": "Knowledge base not found"},
        )
    if not row["has_access"]:
        raise HTTPException(
            status_code=403,
            detail={"message": "Editor access required on this knowledge base"},
        )


# ── Proposal endpoints ───────────────────────────────────────────────────────


@router.get("/v1/kb/{kb_id}/proposals", response_model=list[ProposalSummaryOut])
async def list_kb_proposals(
    kb_id: UUID,
    request: Request,
    user_id: Annotated[str, Depends(get_user_id)],
):
    """List pending curation proposals for a knowledge base (editor+ required)."""
    pool = request.app.state.pool
    is_sa = await is_superadmin(pool, user_id)
    await _require_kb_editor(pool, str(kb_id), user_id, is_sa)
    store = CurationStore(pool)
    rows = await store.list_pending(str(kb_id))
    return [_serialize_proposal(r) for r in rows]


@router.get("/v1/proposals/{proposal_id}", response_model=ProposalOut)
async def get_proposal_detail(
    proposal_id: UUID,
    request: Request,
    user_id: Annotated[str, Depends(get_user_id)],
):
    """Return proposal detail including diff and rationale (editor+ on the KB required)."""
    pool = request.app.state.pool
    store = CurationStore(pool)
    proposal = await store.get_proposal(str(proposal_id))
    if proposal is None:
        raise HTTPException(status_code=404, detail={"message": "Proposal not found"})
    is_sa = await is_superadmin(pool, user_id)
    await _require_kb_editor(pool, str(proposal["kb_id"]), user_id, is_sa)
    return _serialize_proposal(proposal)


@router.post("/v1/proposals/{proposal_id}/approve", status_code=200)
async def approve_proposal(
    proposal_id: UUID,
    request: Request,
    user_id: Annotated[str, Depends(get_user_id)],
):
    """Mark a proposal as approved (editor+ required).

    Transitions status from 'pending' to 'approved'.
    The curator MCP loop (T-009) is responsible for the actual application.
    """
    pool = request.app.state.pool
    store = CurationStore(pool)
    proposal = await store.get_proposal(str(proposal_id))
    if proposal is None:
        raise HTTPException(status_code=404, detail={"message": "Proposal not found"})
    is_sa = await is_superadmin(pool, user_id)
    await _require_kb_editor(pool, str(proposal["kb_id"]), user_id, is_sa)
    updated = await store.set_status(str(proposal_id), "approved", decided_by=user_id)
    if not updated:
        raise HTTPException(
            status_code=409,
            detail={"message": "Proposal is not in a pending state"},
        )
    return {"id": str(proposal_id), "status": "approved"}


@router.post("/v1/proposals/{proposal_id}/reject", status_code=200)
async def reject_proposal(
    proposal_id: UUID,
    request: Request,
    user_id: Annotated[str, Depends(get_user_id)],
):
    """Mark a proposal as rejected (editor+ required).

    Transitions status from 'pending' to 'rejected'.
    """
    pool = request.app.state.pool
    store = CurationStore(pool)
    proposal = await store.get_proposal(str(proposal_id))
    if proposal is None:
        raise HTTPException(status_code=404, detail={"message": "Proposal not found"})
    is_sa = await is_superadmin(pool, user_id)
    await _require_kb_editor(pool, str(proposal["kb_id"]), user_id, is_sa)
    updated = await store.set_status(str(proposal_id), "rejected", decided_by=user_id)
    if not updated:
        raise HTTPException(
            status_code=409,
            detail={"message": "Proposal is not in a pending state"},
        )
    return {"id": str(proposal_id), "status": "rejected"}


@router.post("/v1/kb/{kb_id}/curate-backlog", status_code=200)
async def curate_backlog(
    kb_id: UUID,
    request: Request,
    user_id: Annotated[str, Depends(get_user_id)],
):
    """Reset the curation watermark to epoch so the next curator pass re-processes all documents.

    Only affects the specified KB. The actual re-curation is handled
    asynchronously by the curator MCP loop when it next runs.
    """
    pool = request.app.state.pool
    is_sa = await is_superadmin(pool, user_id)
    await _require_kb_editor(pool, str(kb_id), user_id, is_sa)
    store = CurationStore(pool)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    # reset_watermark forces the value without GREATEST, so epoch always wins
    # even when the current watermark is ahead (e.g. now()).
    await store.reset_watermark(str(kb_id), epoch)
    return {"kb_id": str(kb_id), "queued": True}


# ── Curator settings endpoints (superadmin only) ─────────────────────────────


@router.get("/v1/curator/providers", response_model=ProvidersCatalogOut)
async def get_providers(
    _sa: Annotated[str, Depends(require_superadmin)],
):
    """Return the provider catalog so the UI can render provider-specific fields.

    The catalog is loaded from providers.yaml (config/) and cached in process.
    It never includes secrets (api keys live only in curator_settings).
    """
    return load_catalog()


@router.get("/v1/curator/settings", response_model=CuratorSettingsOut)
async def get_curator_settings(
    _sa: Annotated[str, Depends(require_superadmin)],
    request: Request,
):
    """Return current curator settings. api_key is never included in the response."""
    pool = request.app.state.pool
    store = CurationStore(pool)
    row = await store.get_settings()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={"message": "Curator settings not configured"},
        )
    return _serialize_settings(row)


@router.get(
    "/v1/curator/status",
    response_model=CuratorStatusOut,
    description="Métricas de operación del curador (solo superadmin).",
)
async def get_curator_status(
    _sa: Annotated[str, Depends(require_superadmin)],
    request: Request,
) -> dict:
    """Métricas de operación del curador (solo superadmin)."""
    pool = request.app.state.pool
    return await CurationStore(pool).get_status()


@router.put("/v1/curator/settings", response_model=CuratorSettingsOut, status_code=200)
async def update_curator_settings(
    body: CuratorSettingsIn,
    _sa: Annotated[str, Depends(require_superadmin)],
    request: Request,
):
    """Update curator settings (superadmin only). Returns the updated settings without api_key.

    Params validation:
    - provider_efectivo = body.provider or stored provider
    - params_efectivos  = body.params  or stored params
    - validate_params() is ALWAYS called, even when only provider changes (not params).
      This prevents stale params from persisting when switching providers
      (e.g. openai temperature=1.5 → anthropic where max is 1.0 → clamped to 1.0).
    """
    pool = request.app.state.pool
    store = CurationStore(pool)

    # Fetch current row to resolve effective provider and params
    current = await store.get_settings()
    current_provider = current["provider"] if current else None
    current_params: dict = current.get("params", {}) if current else {}

    provider_efectivo: str = body.provider or current_provider or ""
    params_efectivos: dict = body.params if body.params is not None else current_params

    # Build updates from body fields (params is handled separately via validate_params).
    # api_key="" is treated as "no change" — an HTML form serializes the empty field
    # but we must not overwrite a stored key with an empty string, as that would cause
    # a silent 401 when the curator calls the provider.
    updates = {
        k: v
        for k, v in body.model_dump().items()
        if v is not None and k != "params" and not (k == "api_key" and v == "")
    }

    # Always validate and coerce params against the effective provider.
    # validate_params drops unknown keys and clamps values to [min, max].
    updates["params"] = validate_params(provider_efectivo, params_efectivos)

    updates["updated_by"] = _sa
    await store.update_settings(**updates)

    row = await store.get_settings()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={"message": "Curator settings not configured"},
        )
    return _serialize_settings(row)


# ── List provider models (superadmin only) ───────────────────────────────────


def _parse_models_response(data: dict, pattern: str) -> list[str]:
    """Extract model identifiers from a provider API response.

    pattern format: 'key[].field'  e.g. 'models[].name' or 'data[].id'
    Silently returns [] on unexpected structures to avoid leaking raw provider data.
    """
    parts = pattern.split("[].")
    if len(parts) != 2:
        return []
    key, field = parts
    items = data.get(key, [])
    return [item[field] for item in items if isinstance(item, dict) and field in item]


def _build_auth_headers(schema: dict, api_key: str | None) -> dict[str, str]:
    """Build HTTP request headers from a provider's auth block in the catalog.

    Reads schema['auth']['mode']:
      'none'      — no auth headers (e.g. Ollama)
      'bearer'    — Authorization: Bearer {api_key}
      'x-api-key' — x-api-key: {api_key} plus any extra_headers from the catalog

    extra_headers (e.g. anthropic-version) are always included when present.
    api_key is never logged or returned to the client.
    """
    auth = schema.get("auth", {})
    mode = auth.get("mode", "none")
    headers: dict[str, str] = dict(auth.get("extra_headers", {}))
    if mode == "bearer" and api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    elif mode == "x-api-key" and api_key:
        headers["x-api-key"] = api_key
    return headers


@router.post("/v1/curator/models", response_model=ListModelsOut)
async def list_provider_models(
    body: ListModelsIn,
    _sa: Annotated[str, Depends(require_superadmin)],
    request: Request,
):
    """Query a provider's models endpoint and return the available model IDs.

    Superadmin only. Auth headers are derived from the provider catalog — never
    hardcoded. The api_key is never included in error responses or logs.

    api_key resolution order:
      1. body.api_key (if provided)
      2. stored curator_settings.api_key (if body omits it and provider needs auth)
    """
    schema = provider_schema(body.provider)
    if schema is None:
        raise HTTPException(
            status_code=400,
            detail={"message": f"Unknown provider: {body.provider!r}"},
        )

    auth_mode = schema.get("auth", {}).get("mode", "none")
    api_key = body.api_key
    # Only fetch stored key when the provider actually needs auth and none was supplied.
    if api_key is None and auth_mode != "none":
        pool = request.app.state.pool
        store = CurationStore(pool)
        row = await store.get_settings()
        if row is not None:
            api_key = row.get("api_key")

    # Guard: catch incomplete catalog entries before making any HTTP call.
    models_path = schema.get("models_path")
    models_response_pattern = schema.get("models_response")
    if not models_path or not models_response_pattern:
        raise HTTPException(
            status_code=502,
            detail={
                "message": "Provider catalog entry missing models_path or models_response"
            },
        )

    headers = _build_auth_headers(schema, api_key)
    url = body.base_url.rstrip("/") + models_path

    try:
        async with httpx.AsyncClient(timeout=settings.CURATOR_MODELS_TIMEOUT) as client:
            resp = await client.get(url, headers=headers)
    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail={"message": "Provider request timed out"},
        )
    except httpx.RequestError:
        raise HTTPException(
            status_code=502,
            detail={"message": "Could not reach provider"},
        )

    if resp.status_code in (401, 403):
        raise HTTPException(
            status_code=502,
            detail={"message": "Provider authentication failed"},
        )
    if not resp.is_success:
        raise HTTPException(
            status_code=502,
            detail={"message": f"Provider returned status {resp.status_code}"},
        )

    try:
        data = resp.json()
        models = _parse_models_response(data, models_response_pattern)
    except Exception:
        raise HTTPException(
            status_code=502,
            detail={"message": "Could not parse provider response"},
        )

    return {"models": models}
