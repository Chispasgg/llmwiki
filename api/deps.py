from pathlib import Path
from typing import Annotated, AsyncGenerator

from fastapi import Depends, HTTPException, Request

from config import settings
from infra.auth.api_key import verify_api_key
from scoped_db import ScopedDB
from services.base import DocumentService
from services.export import ExportService


async def get_pool(request: Request):
    return request.app.state.pool


async def get_user_id(request: Request) -> str:
    """Authenticate and return user_id.

    In local mode, auth_provider is a LocalAuthProvider (always returns the fixed user).
    In hosted mode, auth_provider is a CookieSessionAuthProvider (validates HttpOnly cookie).
    The auth path is determined at startup, not here.
    """
    auth_provider = request.app.state.auth_provider
    if not auth_provider:
        raise HTTPException(status_code=503, detail="Auth provider not configured")
    return await auth_provider.get_current_user(request)


async def get_user_service(request: Request):
    user_id = await get_user_id(request)
    return request.app.state.factory.user_service(user_id)


async def is_superadmin(pool, user_id: str) -> bool:
    """Return True if user has superadmin role. Shared by all routers that need this check."""
    if pool is None:
        return False
    row = await pool.fetchrow(
        "SELECT role FROM users WHERE id = $1 AND is_active = true", user_id
    )
    return bool(row and row["role"] == "superadmin")


async def get_kb_service(request: Request):
    user_id = await get_user_id(request)
    is_sa = await is_superadmin(request.app.state.pool, user_id)
    return request.app.state.factory.kb_service(user_id, is_superadmin=is_sa)


async def get_document_service(request: Request):
    user_id = await get_user_id(request)
    is_sa = await is_superadmin(request.app.state.pool, user_id)
    return request.app.state.factory.document_service(user_id, is_superadmin=is_sa)


async def get_scoped_db(
    request: Request,
    pool: Annotated = Depends(get_pool),
) -> AsyncGenerator[ScopedDB, None]:
    """Scoped DB connection.

    In local mode (pool is None, sqlite_db is set), returns a thin wrapper
    around SQLite — no RLS, no transaction management.
    In hosted mode, returns a proper RLS-enforced Postgres connection.

    The branching is on app.state.pool being None, which is set once at startup.
    """
    if pool is None:
        db = request.app.state.sqlite_db
        user_id = await get_user_id(request)
        yield ScopedDB(conn=db, user_id=user_id)
        return

    user_id = await get_user_id(request)
    conn = await pool.acquire()
    tr = conn.transaction()
    await tr.start()
    try:
        yield ScopedDB(conn=conn, user_id=user_id)
        await tr.commit()
    except Exception:
        await tr.rollback()
        raise
    finally:
        await pool.release(conn)


async def get_export_service(
    doc_service: Annotated[DocumentService, Depends(get_document_service)],
) -> ExportService:
    return ExportService(doc_service, Path(settings.WORKSPACE_PATH))


async def require_superadmin(request: Request) -> str:
    """Requires role=superadmin. Only the superadmin account passes."""
    user_id = await get_user_id(request)
    pool = request.app.state.pool
    if pool is not None:
        row = await pool.fetchrow(
            "SELECT role FROM users WHERE id = $1 AND is_active = true", user_id
        )
        if not row or row["role"] != "superadmin":
            raise HTTPException(status_code=403, detail="Superadmin access required")
    return user_id


async def require_admin(request: Request) -> str:
    """Requires role=admin OR superadmin.

    Used for endpoints that admins and superadmins can both access.
    In local mode (pool=None) every user has full access.
    """
    user_id = await get_user_id(request)
    pool = request.app.state.pool
    if pool is not None:
        row = await pool.fetchrow(
            "SELECT role FROM users WHERE id = $1 AND is_active = true", user_id
        )
        if not row or row["role"] not in ("admin", "superadmin"):
            raise HTTPException(status_code=403, detail="Admin access required")
    return user_id


async def get_workspace_service(request: Request):
    user_id = await get_user_id(request)
    pool = getattr(request.app.state, "pool", None)
    is_sa = await is_superadmin(pool, user_id)
    return request.app.state.factory.workspace_service(user_id, is_superadmin=is_sa)


async def get_user_id_flexible(request: Request) -> str:
    """Return user_id from cookie session OR Bearer API key.

    Tries the standard cookie path first (get_user_id).  Falls back to
    Authorization: Bearer sv_<key> only on 401/403 (unauthenticated/forbidden).
    Any other status (e.g. 503 auth provider not configured) is propagated as-is
    to avoid masking infrastructure errors as spurious auth failures.
    Used only by the new image-upload endpoint; existing endpoints are unaffected.
    """
    try:
        return await get_user_id(request)
    except HTTPException as exc:
        if exc.status_code not in (401, 403):
            raise

    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header[len("Bearer ") :]
        uid = await verify_api_key(request.app.state.pool, token)
        if uid:
            return uid

    raise HTTPException(status_code=401, detail="Credenciales ausentes o inválidas")
