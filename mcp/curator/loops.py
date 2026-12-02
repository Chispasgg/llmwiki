"""Bucles de generación y aplicación del curador de coherencia.

Dos funciones independientes, pensadas para ser llamadas desde los wrappers
de lifespan (T-010):

  run_curation_pass  — genera propuestas `pending` para documentos modificados.
  run_apply_pass     — aplica las propuestas `approved` de forma atómica.

Ninguna gestiona el scheduler; eso es responsabilidad del llamador
(ver `mcp/server_main.py` y T-010).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone

from curator.context import related_pages
from curator.parse import parse_curation_response
from curator.prompt import compose_prompt
from vaultfs.postgres import PostgresVaultFS

logger = logging.getLogger(__name__)


def _build_user_message(doc: dict, related: list[dict]) -> str:
    """Construye el mensaje de usuario para el LLM.

    Incluye el título y el contenido completo de la página a revisar, seguido
    del contenido de las páginas relacionadas recuperadas por búsqueda híbrida.
    El formato es Markdown simple para que cualquier modelo lo entienda.
    """
    title = doc.get("title") or doc.get("path") or "Unknown"
    content = doc.get("content") or ""
    lines: list[str] = [f"# {title}", "", content]

    if related:
        lines += ["", "---", "# Páginas relacionadas", ""]
        for page in related:
            page_title = page.get("title") or page.get("path") or "Unknown"
            page_content = page.get("content") or ""
            lines += [f"## {page_title}", "", page_content, ""]

    return "\n".join(lines)


async def run_curation_pass(
    pool,
    kb_row: dict,
    *,
    store,
    llm,
    prompt_dir: str,
    settings: dict,
) -> int:
    """Genera propuestas de curación para documentos modificados desde la última marca de agua.

    Args:
        pool:       asyncpg pool (no usado directamente; pasado por convención del patrón
                    de lifespan y disponible para extensiones futuras).
        kb_row:     Fila de knowledge_bases con al menos: id, user_id, slug.
        store:      CuratorProposalStore — acceso a datos del curador.
        llm:        CuratorLLM — cliente LLM enchufable.
        prompt_dir: Ruta al directorio del prompt del curador.
        settings:   Config resuelta del curador (dict de resolve_curator_config).

    Returns:
        Número de propuestas insertadas en esta pasada.
    """
    kb_id = kb_row["id"]
    user_id = kb_row["user_id"]

    fs = PostgresVaultFS(user_id)

    watermark = await store.get_watermark(kb_id)
    if watermark is None:
        # Primera activación: establecer la marca al momento actual y no procesar
        # el backlog existente. Decisión de producto: al activar el curador, solo
        # se cura lo NUEVO. El backlog existente se cura a demanda poniendo el
        # watermark al epoch desde la API (T-011).
        await store.set_watermark(kb_id, datetime.now(timezone.utc))
        return 0

    docs = await store.docs_changed_since(kb_id, watermark)

    # Leer el prompt una sola vez para toda la pasada (no por documento).
    system_text, prompt_version = compose_prompt(prompt_dir)

    created = 0
    for doc in docs:
        doc_id = doc["id"]

        if await store.has_open_proposal(doc_id):
            # Ya existe una propuesta pendiente o aprobada para este documento:
            # la activa se revisa antes de generar una nueva, evitando duplicados.
            logger.debug("curator: skipping doc %s (open proposal exists)", doc_id)
            continue

        # Recuperar páginas relacionadas para enriquecer el contexto del LLM.
        try:
            related = await related_pages(fs, kb_id, doc)
        except Exception:
            logger.warning(
                "curator: related_pages failed for doc %s", doc_id, exc_info=True
            )
            related = []

        user_message = _build_user_message(doc, related)

        try:
            response_text = await llm.complete(system_text, user_message)
        except Exception:
            logger.warning("curator: LLM call failed for doc %s", doc_id, exc_info=True)
            continue

        proposal = parse_curation_response(response_text)
        if proposal is None:
            # LLM devolvió texto no parseable: registrar y seguir con el siguiente doc.
            # No se crashea el bucle (robustez ante modelos que fallan puntualmente).
            logger.warning("curator: LLM response not parseable for doc %s", doc_id)
            continue

        result = await store.insert_proposal(
            kb_id=kb_id,
            document_id=doc_id,
            proposed_content=proposal.proposed_content,
            hunks=proposal.hunks,
            rationale=proposal.rationale,
            category=proposal.category,
            base_version=doc["version"],
            provider=settings.get("provider", ""),
            model=settings.get("model", ""),
            prompt_version=prompt_version,
        )
        # None indica UniqueViolationError absorbido por el store: no contar.
        if result is not None:
            created += 1

    # Avanzar la marca de agua siempre, aunque no se haya creado ninguna propuesta.
    await store.set_watermark(kb_id, datetime.now(timezone.utc))
    return created


async def run_apply_pass(
    pool,
    *,
    store,
    fs_factory: Callable[[str], object],
) -> dict:
    """Aplica las propuestas aprobadas de forma atómica.

    Args:
        pool:       asyncpg pool (no usado directamente; pasado por convención).
        store:      CuratorProposalStore — acceso a datos del curador.
        fs_factory: Callable (user_id) -> VaultFS. Permite inyectar fakes en tests.
                    En producción: lambda user_id: PostgresVaultFS(user_id).

    Returns:
        Diccionario de contadores por resultado:
        {"applied": N, "stale": M, "not_found": K, ...}.
        Las claves reflejan el campo `status` (ok) o `reason` (no-ok) de apply_curation.
    """
    proposals = await store.list_approved()
    counts: dict[str, int] = {}

    for proposal in proposals:
        user_id = proposal["user_id"]
        proposal_id = proposal["id"]

        fs = fs_factory(user_id)
        try:
            result = await fs.apply_curation(proposal_id)
        except Exception:
            logger.warning(
                "curator: apply_curation raised for proposal %s",
                proposal_id,
                exc_info=True,
            )
            counts["error"] = counts.get("error", 0) + 1
            continue

        # Normalizar la clave: status cuando ok, reason cuando no-ok.
        if result.get("ok"):
            key = result.get("status", "unknown")
        else:
            key = result.get("reason", "unknown")

        counts[key] = counts.get(key, 0) + 1

    return counts
