"""Capa de acceso a datos del curador en mcp/.

Duplicado consciente de api/services/curation_store.py para mantener el
aislamiento de módulos (mcp/ no importa de api/). Contiene únicamente los
métodos que los bucles del curador necesitan; la lógica de approve/reject
vive en la API (api/services/curation_store.py).

El SQL es el mismo que usa api/services/curation_store.py como referencia.
Candidato a capa compartida futura en shared/ si la duplicación se convierte
en deuda de mantenimiento significativa.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

import asyncpg

logger = logging.getLogger(__name__)


class CuratorProposalStore:
    """Acceso a datos del curador para los bucles de generación y aplicación.

    Args:
        pool: asyncpg pool o conexión compatibles con fetchrow/fetch/fetchval/execute.
    """

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    # ------------------------------------------------------------------
    # Documentos modificados desde la marca de agua
    # ------------------------------------------------------------------

    async def docs_changed_since(
        self, kb_id: str, since: datetime, cutoff: datetime
    ) -> list[dict]:
        """Devuelve documentos de una KB con updated_at en (since, cutoff].

        El parámetro ``cutoff`` debe capturarse ANTES de esta llamada para evitar
        la ventana de pérdida de datos: docs editados mientras se procesa el pase
        quedarían dentro del rango procesado pero no habrían sido incluidos en el
        fetch, y serían silenciosamente omitidos al avanzar el watermark a now().

        Incluye title, content y updated_at (a diferencia de la versión en api/)
        para que el bucle pueda construir el contexto del prompt y avanzar el
        watermark conservadoramente, sin consultas adicionales.
        Solo documentos no archivados.
        """
        rows = await self._pool.fetch(
            """
            SELECT id, path, title, content, version, updated_at
            FROM documents
            WHERE knowledge_base_id = $1::uuid
              AND updated_at > $2
              AND updated_at <= $3
              AND NOT archived
              AND status = 'ready'
            ORDER BY updated_at ASC
            """,
            kb_id,
            since,
            cutoff,
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Propuestas
    # ------------------------------------------------------------------

    async def has_open_proposal(self, document_id: str) -> bool:
        """True si existe una propuesta en estado 'pending' o 'approved' para el documento."""
        exists = await self._pool.fetchval(
            """
            SELECT EXISTS(
                SELECT 1 FROM curation_proposals
                WHERE document_id = $1::uuid
                  AND status IN ('pending', 'approved')
            )
            """,
            document_id,
        )
        return bool(exists)

    async def insert_proposal(
        self,
        *,
        kb_id: str,
        document_id: str,
        proposed_content: str,
        hunks: list[dict],
        rationale: str,
        category: str,
        base_version: int,
        provider: str,
        model: str,
        prompt_version: str,
    ) -> dict | None:
        """Inserta una propuesta con status='pending'.

        Captura UniqueViolationError (índice único parcial uq_open_proposal:
        un documento no puede tener dos propuestas abiertas simultáneamente) y
        devuelve None para que el llamador pueda continuar sin crashear.

        Dos pases concurrentes pueden comprobar has_open_proposal antes de
        que ninguno haya insertado; el índice es la barrera definitiva de
        la consistencia y este método es el lugar correcto para absorber el
        error resultante.
        """
        try:
            row = await self._pool.fetchrow(
                """
                INSERT INTO curation_proposals
                    (kb_id, document_id, proposed_content, hunks, rationale,
                     category, base_version, provider, model, prompt_version)
                VALUES
                    ($1::uuid, $2::uuid, $3, $4::jsonb, $5,
                     $6, $7, $8, $9, $10)
                RETURNING *
                """,
                kb_id,
                document_id,
                proposed_content,
                json.dumps(hunks),
                rationale,
                category,
                base_version,
                provider,
                model,
                prompt_version,
            )
            return dict(row) if row is not None else None
        except asyncpg.exceptions.UniqueViolationError as e:
            # Solo absorber la violación del índice parcial uq_open_proposal
            # (un documento no puede tener dos propuestas abiertas simultáneamente).
            # Cualquier otra UniqueViolationError (ej. PK duplicada por bug de lógica)
            # es un error inesperado que debe propagarse.
            if e.constraint_name != "uq_open_proposal":
                raise
            logger.debug(
                "curator store: proposal already exists for document %s (skipped)",
                document_id,
            )
            return None

    async def list_approved(self, limit: int = 50) -> list[dict]:
        """Devuelve propuestas con status='approved' con el user_id del dueño de la KB.

        JOIN con knowledge_bases necesario para obtener el user_id: el bucle
        aplicador construye PostgresVaultFS(user_id) por propuesta.
        """
        rows = await self._pool.fetch(
            """
            SELECT p.id, p.kb_id, p.document_id, p.proposed_content,
                   p.hunks, p.rationale, p.category, p.base_version,
                   p.decided_by, kb.user_id::text AS user_id
            FROM curation_proposals p
            JOIN knowledge_bases kb ON kb.id = p.kb_id
            WHERE p.status = 'approved'
            ORDER BY p.created_at ASC
            LIMIT $1
            """,
            limit,
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Marca de agua (pase incremental)
    # ------------------------------------------------------------------

    async def get_watermark(self, kb_id: str) -> datetime | None:
        """Devuelve last_curated_at para la KB, o None si no existe todavía."""
        return await self._pool.fetchval(
            "SELECT last_curated_at FROM curation_watermark WHERE kb_id = $1::uuid",
            kb_id,
        )

    async def set_watermark(self, kb_id: str, ts: datetime) -> None:
        """Upsert de la marca de agua.

        Usa GREATEST para que pases solapados no puedan retroceder la marca:
        si un worker concurrente ya avanzó el watermark a T2 > ts, se conserva T2.
        """
        await self._pool.execute(
            """
            INSERT INTO curation_watermark (kb_id, last_curated_at)
            VALUES ($1::uuid, $2)
            ON CONFLICT (kb_id) DO UPDATE
                SET last_curated_at = GREATEST(
                    curation_watermark.last_curated_at,
                    EXCLUDED.last_curated_at
                )
            """,
            kb_id,
            ts,
        )

    # ------------------------------------------------------------------
    # Momento de la última pasada del curador
    # ------------------------------------------------------------------

    async def set_last_run(self, ts: datetime) -> None:
        """Sella el momento de la última pasada del curador en la fila singleton.

        Solo se llama cuando la pasada se ejecuta de verdad (habilitado + LLM
        disponible). La columna last_run_at es nullable: NULL significa «nunca».
        """
        await self._pool.execute(
            "UPDATE curator_settings SET last_run_at = $1 WHERE id = true",
            ts,
        )
