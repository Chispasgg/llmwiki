"""MCP server — server mode with API key authentication.

Usage:
    DATABASE_URL=postgresql://... uvicorn server_main:app --port 1501
"""

import asyncio
import contextlib
import logging
import os
from datetime import datetime, timezone
from urllib.parse import urlparse

import asyncpg
import uvicorn
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from api_key_verifier import ApiKeyVerifier
from config import settings
from db import get_pool
from linter.policy import load_policy
from linter.reconcile import reconcile_comments
from linter.runner import run_lint
from tools import register
from vaultfs import PostgresVaultFS
from curator.llm import build_curator_llm
from curator.loops import run_apply_pass, run_curation_pass
from curator.settings import resolve_curator_config
from curator.store import CuratorProposalStore

logger = logging.getLogger(__name__)

_pool: asyncpg.Pool | None = None


class _DeferredVerifier(TokenVerifier):
    """Lazy wrapper that populates after pool is ready."""

    def __init__(self) -> None:
        self._inner: ApiKeyVerifier | None = None

    async def verify_token(self, token: str) -> AccessToken | None:
        if self._inner is None:
            return None
        return await self._inner.verify_token(token)


_verifier = _DeferredVerifier()

mcp = FastMCP(
    "LLM Wiki",
    host="0.0.0.0",  # avoids auto-enabling DNS rebinding protection (default is 127.0.0.1)
    instructions=(
        "You are connected to the team LLM Wiki. "
        "Call the `guide` tool first to see the wiki and learn the workflow."
    ),
    auth=AuthSettings(
        issuer_url=settings.MCP_URL,  # type: ignore[arg-type]
        resource_server_url=settings.MCP_URL,  # type: ignore[arg-type]
    ),
    token_verifier=_verifier,
)


def _get_user_id(ctx):
    from mcp.server.auth.middleware.auth_context import get_access_token

    token = get_access_token()
    if not token or not token.client_id:
        raise RuntimeError("Not authenticated")
    return token.client_id


register(mcp, _get_user_id, lambda user_id: PostgresVaultFS(user_id))


async def _lint_loop() -> None:
    """Bucle programado de lint: recorre todas las KBs y reconcilia comentarios."""
    await asyncio.sleep(60)  # gracia inicial para no disparar al arrancar
    while True:
        try:
            pool = await get_pool()
            kbs = await pool.fetch(
                "SELECT id::text, slug, user_id::text FROM knowledge_bases"
            )
            for kb in kbs:
                try:
                    fs = PostgresVaultFS(kb["user_id"])
                    policy = load_policy(kb["slug"], settings.LINT_CONFIG_DIR)
                    findings = await run_lint(
                        fs, kb["id"], kb["slug"], settings.LINT_CONFIG_DIR
                    )
                    stats = await reconcile_comments(
                        pool, kb["id"], findings, policy["comment_checks"]
                    )
                    logger.info("lint cycle kb=%s: %s", kb["slug"], stats)
                except Exception:
                    logger.warning(
                        "lint cycle failed for kb=%s", kb["slug"], exc_info=True
                    )
        except Exception:
            logger.warning("lint cycle failed", exc_info=True)
        await asyncio.sleep(settings.LINT_INTERVAL_MINUTES * 60)


async def _run_curator_iteration(pool, settings) -> int:
    """Una pasada del curador: generación + aplicación de propuestas.

    Extrae la lógica de una sola iteración del bucle del curador para que sea
    testeable sin mock de asyncio.sleep ni del while infinito.

    Args:
        pool:     asyncpg pool.
        settings: Settings object (mcp/config.py).

    Returns:
        Intervalo en segundos para dormir antes de la siguiente iteración.
        Si la configuración es inválida (ValueError), devuelve el fallback del env.
    """
    fallback = max(settings.CURATOR_INTERVAL_MINUTES, 1) * 60

    try:
        cfg = await resolve_curator_config(pool, settings)
    except ValueError as exc:
        logger.warning(
            "curator: configuración inválida (%s), curador deshabilitado", exc
        )
        return fallback

    interval = cfg["interval_minutes"] * 60

    if not cfg["enabled"]:
        return interval

    llm = build_curator_llm(cfg)
    if llm is None:
        logger.warning(
            "curator: LLM no disponible (configuración incompleta), omitiendo pase"
        )
        return interval

    store = CuratorProposalStore(pool)
    kbs = await pool.fetch("SELECT id::text, slug, user_id::text FROM knowledge_bases")
    for kb in kbs:
        try:
            await run_curation_pass(
                pool,
                kb,
                store=store,
                llm=llm,
                prompt_dir=settings.CURATOR_PROMPT_DIR,
                settings=cfg,
            )
        except Exception:
            logger.warning(
                "curator: generation pass failed for kb=%s", kb["slug"], exc_info=True
            )

    try:
        await run_apply_pass(
            pool,
            store=store,
            fs_factory=lambda uid: PostgresVaultFS(uid),
        )
    except Exception:
        logger.warning("curator: apply pass failed", exc_info=True)

    try:
        await store.set_last_run(datetime.now(timezone.utc))
    except Exception:
        logger.warning("curator: no se pudo sellar last_run_at", exc_info=True)

    return interval


async def _curator_loop() -> None:
    """Bucle programado del curador: genera propuestas y aplica aprobadas."""
    await asyncio.sleep(60)  # gracia inicial para no disparar al arrancar
    while True:
        interval = max(settings.CURATOR_INTERVAL_MINUTES, 1) * 60
        try:
            pool = await get_pool()
            interval = await _run_curator_iteration(pool, settings)
        except Exception:
            logger.warning("curator cycle failed", exc_info=True)
        await asyncio.sleep(interval)


async def health(request):
    return PlainTextResponse("OK")


app = mcp.streamable_http_app()

# streamable_http_app() hardcodes its own lifespan (session_manager.run()) and ignores
# the lifespan= param passed to FastMCP. We capture the SDK lifespan and wrap it so our
# pool/verifier init runs first, then the SDK lifespan continues normally.
_sdk_lifespan = app.router.lifespan_context


@contextlib.asynccontextmanager
async def _combined_lifespan(scope):
    global _pool
    _pool = await asyncpg.create_pool(settings.DATABASE_URL, min_size=1, max_size=5)
    _verifier._inner = ApiKeyVerifier(_pool)
    logger.info("MCP server_main started — auth: api-key, db: postgres")

    lint_task = None
    if settings.LINT_INTERVAL_MINUTES > 0:
        lint_task = asyncio.create_task(_lint_loop())

    curator_task = None
    if settings.CURATOR_INTERVAL_MINUTES > 0:
        curator_task = asyncio.create_task(_curator_loop())

    try:
        async with _sdk_lifespan(scope):
            yield
    finally:
        if lint_task is not None:
            lint_task.cancel()
            try:
                await lint_task
            except asyncio.CancelledError:
                pass
        if curator_task is not None:
            curator_task.cancel()
            try:
                await curator_task
            except asyncio.CancelledError:
                pass
        await _pool.close()
        logger.info("MCP server_main stopped — db pool closed")


app.router.lifespan_context = _combined_lifespan
app.router.routes.insert(0, Route("/health", health))


if __name__ == "__main__":
    port = int(os.getenv("PORT", str(urlparse(settings.MCP_URL).port or 1501)))
    uvicorn.run(app, host="0.0.0.0", port=port)
