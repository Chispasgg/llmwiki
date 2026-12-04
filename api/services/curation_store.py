"""Capa de acceso a datos del curador de coherencia de la wiki.

Encapsula todas las consultas sobre las tablas:
  - curation_proposals   (propuestas generadas por el curador LLM)
  - curation_watermark   (marca de agua de pase incremental por KB)
  - curator_settings     (configuración singleton; singleton id=true)

Solo modo hosted (asyncpg). No importar ni instanciar aquí config de MCP.

Guardas de estado en set_status
--------------------------------
El UPDATE usa WHERE id=... AND status IN (<estados_válidos>) RETURNING id.
Si la propuesta no está en un estado permitido, RETURNING devuelve 0 filas
(fetchrow → None) y el método devuelve False. Esto garantiza que las
transiciones de estado sean coherentes sin bloqueos adicionales.

  'approved'  — solo desde 'pending'       (acción humana; decided_by obligatorio)
  'rejected'  — solo desde 'pending'       (acción humana; decided_by obligatorio)
  'stale'     — desde 'pending' o 'approved' (transición automática; decided_by opcional)
  'applied'   — solo desde 'approved'      (apply_curation; decided_by opcional)
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

# Mapeo new_status → estados desde los que se puede transicionar.
# La guarda SQL usa IN (...) con estos valores.
_VALID_FROM: dict[str, tuple[str, ...]] = {
    "approved": ("pending",),
    "rejected": ("pending",),
    "stale": ("pending", "approved"),
    "applied": ("approved",),
}

# Transiciones que representan una decisión humana explícita: decided_by es obligatorio.
_REQUIRES_ACTOR: frozenset[str] = frozenset({"approved", "rejected"})

# Columnas permitidas en update_settings para evitar inyección SQL.
_SETTINGS_UPDATABLE: frozenset[str] = frozenset(
    {
        "enabled",
        "interval_minutes",
        "provider",
        "model",
        "base_url",
        "api_key",
        "updated_by",
        "params",
    }
)


def _decode_hunks(value: Any) -> list:
    """Normaliza el campo hunks a lista Python.

    asyncpg devuelve columnas JSONB como str en algunas versiones del driver;
    los mocks de test devuelven listas directamente. Esta función garantiza
    que el caller siempre reciba una lista, independientemente del origen.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return json.loads(value)
    return list(value)


def _decode_params(value: Any) -> dict:
    """Normaliza el campo params a dict Python.

    asyncpg devuelve columnas JSONB como str en algunas versiones del driver;
    los mocks de test devuelven dicts directamente. Esta función garantiza
    que el caller siempre reciba un dict, independientemente del origen.
    """
    if not value:
        return {}
    if isinstance(value, str):
        return json.loads(value)
    return dict(value)


class CurationStore:
    """Acceso a datos del curador de coherencia.

    Args:
        pool: asyncpg pool o conexión (compatible con fetchrow/fetch/fetchval/execute).
    """

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    # ------------------------------------------------------------------
    # Propuestas
    # ------------------------------------------------------------------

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
    ) -> dict:
        """Inserta una nueva propuesta con status='pending' y devuelve la fila."""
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
        result = dict(row)
        result["hunks"] = _decode_hunks(result.get("hunks"))
        return result

    async def get_proposal(self, proposal_id: str) -> dict | None:
        """Devuelve la fila de una propuesta por su id, o None si no existe."""
        row = await self._pool.fetchrow(
            "SELECT * FROM curation_proposals WHERE id = $1::uuid",
            proposal_id,
        )
        if row is None:
            return None
        result = dict(row)
        result["hunks"] = _decode_hunks(result.get("hunks"))
        return result

    async def list_pending(self, kb_id: str) -> list[dict]:
        """Devuelve todas las propuestas en estado 'pending' de una KB."""
        rows = await self._pool.fetch(
            """
            SELECT * FROM curation_proposals
            WHERE kb_id = $1::uuid
              AND status = 'pending'
            ORDER BY created_at ASC
            """,
            kb_id,
        )
        result = []
        for r in rows:
            row = dict(r)
            row["hunks"] = _decode_hunks(row.get("hunks"))
            result.append(row)
        return result

    async def set_status(
        self,
        proposal_id: str,
        status: str,
        decided_by: str | None = None,
    ) -> bool:
        """Transiciona el estado de una propuesta aplicando la guarda de estado.

        La guarda impide cambios desde estados terminales (rejected, stale,
        applied). El UPDATE solo afecta a filas cuyo estado actual esté en el
        conjunto de estados válidos de origen para el nuevo estado.

        decided_at se escribe solo cuando decided_by no es None. Las
        transiciones automáticas (stale, applied desde apply_curation) no
        pasan actor y dejan decided_at intacto.

        Returns:
            True si la fila fue actualizada; False si la guarda lo impidió.

        Raises:
            ValueError: si status no es un valor conocido o si las
                transiciones que requieren actor (approved, rejected) se
                invocan sin decided_by.
        """
        if status not in _VALID_FROM:
            raise ValueError(f"Estado desconocido: {status!r}")

        if status in _REQUIRES_ACTOR and decided_by is None:
            raise ValueError(
                f"set_status({status!r}) requiere decided_by (acción humana)"
            )

        valid_from = _VALID_FROM[status]
        # Construir IN ('pending','approved') literalmente — valores son constantes internas.
        in_clause = ", ".join(f"'{s}'" for s in valid_from)

        row = await self._pool.fetchrow(
            f"""
            UPDATE curation_proposals
            SET
                status     = $2,
                decided_at = CASE WHEN $3::uuid IS NOT NULL THEN now() ELSE decided_at END,
                decided_by = COALESCE($3::uuid, decided_by)
            WHERE id = $1::uuid
              AND status IN ({in_clause})
            RETURNING id
            """,
            proposal_id,
            status,
            decided_by,
        )
        return row is not None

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

    # ------------------------------------------------------------------
    # Documentos modificados desde la marca de agua
    # ------------------------------------------------------------------

    async def docs_changed_since(self, kb_id: str, since: datetime) -> list[dict]:
        """Devuelve documentos de una KB con updated_at > since.

        Usado por el bucle del curador para el pase incremental.
        Solo devuelve documentos no archivados.
        """
        rows = await self._pool.fetch(
            """
            SELECT id, path, updated_at, version
            FROM documents
            WHERE knowledge_base_id = $1::uuid
              AND updated_at > $2
              AND NOT archived
            ORDER BY updated_at ASC
            """,
            kb_id,
            since,
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Marca de agua (pase incremental)
    # ------------------------------------------------------------------

    async def get_watermark(self, kb_id: str) -> datetime | None:
        """Devuelve last_curated_at para la KB, o None si no existe."""
        return await self._pool.fetchval(
            "SELECT last_curated_at FROM curation_watermark WHERE kb_id = $1::uuid",
            kb_id,
        )

    async def set_watermark(self, kb_id: str, ts: datetime) -> None:
        """Upsert de la marca de agua para una KB.

        Usa GREATEST para que pases solapados no puedan retroceder la marca:
        si un worker concurrent ya avanzó el watermark a T2 > ts, se conserva T2.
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

    async def reset_watermark(self, kb_id: str, ts: datetime) -> None:
        """Fuerza el watermark a `ts` sin usar GREATEST (el valor siempre gana).

        Usar exclusivamente para el backlog bajo demanda (curate-backlog), donde
        el objetivo es retroceder la marca hacia el pasado para que el próximo
        pase del curador reprocese todos los documentos existentes de la KB.

        NO usar para pases concurrentes: ese caso usa set_watermark (GREATEST)
        para que el avance nunca retroceda ante race conditions.
        """
        await self._pool.execute(
            """
            INSERT INTO curation_watermark (kb_id, last_curated_at)
            VALUES ($1::uuid, $2)
            ON CONFLICT (kb_id) DO UPDATE
                SET last_curated_at = EXCLUDED.last_curated_at
            """,
            kb_id,
            ts,
        )

    # ------------------------------------------------------------------
    # Configuración del curador (singleton)
    # ------------------------------------------------------------------

    async def get_settings(self) -> dict | None:
        """Devuelve la fila singleton de curator_settings, o None si no existe.

        El dict incluye api_key para uso interno del bucle del curador.
        Los routers HTTP deben proyectar/filtrar este campo y nunca enviarlo
        al cliente.
        """
        row = await self._pool.fetchrow(
            """
            SELECT enabled, interval_minutes, provider, model,
                   base_url, api_key, updated_at, updated_by, params, last_run_at
            FROM curator_settings
            WHERE id = true
            """
        )
        if row is None:
            return None
        result = dict(row)
        result["params"] = _decode_params(result.get("params"))
        return result

    async def get_status(self) -> dict:
        """Devuelve métricas de operación del curador.

        Claves devueltas:
          last_run_at    — último inicio de pase del curador (curator_settings);
                           None si el curador nunca ha arrancado.
          reviewed_wikis — número de KBs con marca de agua registrada
                           (curation_watermark); cada fila representa una KB
                           que ha pasado por el curador al menos una vez.
          curated_wikis  — número de KBs distintas con al menos una propuesta
                           aplicada (curation_proposals WHERE status='applied');
                           COUNT(DISTINCT kb_id) evita contar la misma KB varias
                           veces si tiene múltiples propuestas aplicadas.
        """
        last_run_at = await self._pool.fetchval(
            "SELECT last_run_at FROM curator_settings WHERE id = true"
        )
        reviewed_wikis = await self._pool.fetchval(
            "SELECT COUNT(*) FROM curation_watermark"
        )
        curated_wikis = await self._pool.fetchval(
            "SELECT COUNT(DISTINCT kb_id) FROM curation_proposals WHERE status = 'applied'"
        )
        return {
            "last_run_at": last_run_at,
            "reviewed_wikis": int(reviewed_wikis),
            "curated_wikis": int(curated_wikis),
        }

    async def update_settings(self, **campos: Any) -> None:
        """Actualiza columnas de curator_settings (UPDATE parcial).

        Solo se actualizan las columnas en _SETTINGS_UPDATABLE; los campos
        desconocidos se ignoran en silencio para evitar inyección SQL.
        No hace nada si no se pasa ningún campo válido.

        La columna params (jsonb) recibe trato especial: el valor se serializa
        con json.dumps y el placeholder incluye ::jsonb (igual que hunks en
        insert_proposal). El resto de columnas no llevan cast.
        """
        pairs = [(k, v) for k, v in campos.items() if k in _SETTINGS_UPDATABLE]
        if not pairs:
            return

        # Construir SET con cast ::jsonb solo para params.
        set_parts = []
        values = []
        for i, (k, v) in enumerate(pairs):
            if k == "params":
                set_parts.append(f"params = ${i + 1}::jsonb")
                values.append(json.dumps(v))
            else:
                set_parts.append(f"{k} = ${i + 1}")
                values.append(v)
        set_parts.append("updated_at = now()")
        sql = f"UPDATE curator_settings SET {', '.join(set_parts)} WHERE id = true"
        await self._pool.execute(sql, *values)
