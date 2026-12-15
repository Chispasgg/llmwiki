"""Barrido de fondo del broker: caduca mensajes y elimina canales abandonados."""

import asyncio
import logging

from services.broker.settings import get_settings

logger = logging.getLogger(__name__)


def _rows(status: str) -> int:
    # asyncpg devuelve el tag del comando, p. ej. "DELETE 3".
    return int(status.split()[-1])


# Condiciones sobre `c` (broker_channels). $1 = cleanup (s), $2 = presence timeout (s).
# Sin agentes presentes y sin actividad (escucha, unión o salida de sus agentes; o la
# alta del canal si no tiene agentes) desde hace al menos `cleanup` segundos.
_ABANDONADO_SQL = """
    NOT EXISTS (
        SELECT 1 FROM broker_agents a
        WHERE a.channel_id = c.id AND a.left_at IS NULL
          AND COALESCE(a.last_listen_at, a.joined_at)
              > statement_timestamp() - ($2::int * interval '1 second')
    )
    AND COALESCE((
        SELECT MAX(GREATEST(COALESCE(a.last_listen_at, a.joined_at),
                            COALESCE(a.left_at, a.joined_at)))
        FROM broker_agents a WHERE a.channel_id = c.id
    ), c.created_at) <= statement_timestamp() - ($1::int * interval '1 second')
"""


async def barrer(pool) -> dict:
    """Un pase: borra mensajes caducados y luego canales abandonados (con sus
    agentes y mensajes por ON DELETE CASCADE). Devuelve los contadores."""
    cfg = await get_settings(pool)

    async with pool.acquire() as conn:
        async with conn.transaction():
            caducados = _rows(
                await conn.execute(
                    "DELETE FROM broker_messages WHERE expires_at <= statement_timestamp()"
                )
            )
            # Primero se bloquean los canales candidatos (los que una unión está
            # tocando se saltan) y después se evalúa el predicado completo con una
            # instantánea nueva: una unión concurrente (`unirse` bloquea el canal) no
            # puede colar un agente entre la decisión y el borrado.
            candidatos = await conn.fetch(
                """
                SELECT id FROM broker_channels c
                WHERE c.created_at <= statement_timestamp() - ($1::int * interval '1 second')
                FOR UPDATE SKIP LOCKED
                """,  # noqa: S608
                cfg.channel_cleanup_seconds,
            )
            eliminados = _rows(
                await conn.execute(
                    f"""
                    DELETE FROM broker_channels c
                    WHERE c.id = ANY($3::uuid[]) AND {_ABANDONADO_SQL}
                    """,  # noqa: S608 (fragmento SQL fijo, valores parametrizados)
                    cfg.channel_cleanup_seconds,
                    cfg.presence_timeout_seconds,
                    [r["id"] for r in candidatos],
                )
            )
    return {"mensajes_caducados": caducados, "canales_eliminados": eliminados}


async def sweep_loop(pool, interval_seconds: int) -> None:
    """Bucle de fondo: un barrido cada `interval_seconds`. Un fallo se registra y no
    mata el bucle; termina solo al cancelarse la tarea (CancelledError no es Exception)."""
    while True:
        try:
            stats = await barrer(pool)
            if stats["mensajes_caducados"] or stats["canales_eliminados"]:
                logger.info("broker sweep: %s", stats)
        except Exception:
            logger.warning("broker sweep failed", exc_info=True)
        await asyncio.sleep(interval_seconds)
