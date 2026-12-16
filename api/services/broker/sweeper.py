"""Barrido de fondo del broker: caduca mensajes y elimina canales abandonados."""

import asyncio
import logging

from services.broker.channels import BROKER_SYSTEM_SENDER
from services.broker.messages import KIND_CADUCADO, KIND_MENSAJE
from services.broker.settings import get_settings

logger = logging.getLogger(__name__)


AVISO_CADUCADO_BODY = "mensaje caducado sin leer"

# Borra los caducados y, solo por cada 'mensaje' (nunca por acuse/respuesta/caducado,
# para evitar cascadas), avisa al emisor en la misma sentencia y transacción.
# $1 = ahora, $2 = vida del aviso (s), $3 = remitente, $4 = cuerpo, $5 = kind del
# aviso, $6 = kind que genera aviso.
_CADUCAR_SQL = """
    WITH borrados AS (
        DELETE FROM broker_messages WHERE expires_at <= $1
        RETURNING id, channel_id, from_agent, kind
    ),
    avisos AS (
        INSERT INTO broker_messages
            (channel_id, from_agent, to_agent, body, kind, in_reply_to, expires_at)
        SELECT channel_id, $3, from_agent, $4, $5, id,
               $1 + ($2::int * interval '1 second')
        FROM borrados WHERE kind = $6
        RETURNING 1
    )
    SELECT (SELECT count(*) FROM borrados) AS caducados,
           (SELECT count(*) FROM avisos) AS avisos
"""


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
            # Referencia temporal común para la caducidad de mensajes.
            ahora = await conn.fetchval("SELECT statement_timestamp()")
            return await _barrer_en(conn, cfg, ahora)


async def _barrer_en(conn, cfg, ahora) -> dict:
    """Cuerpo del barrido; `conn` ya está dentro de una transacción."""
    cad = await conn.fetchrow(
        _CADUCAR_SQL,
        ahora,
        cfg.msg_expiry_seconds,
        BROKER_SYSTEM_SENDER,
        AVISO_CADUCADO_BODY,
        KIND_CADUCADO,
        KIND_MENSAJE,
    )
    # Se bloquean los canales candidatos (los que una unión está tocando se saltan) y
    # TAMBIÉN sus agentes: el registro y el refresco de escucha del stream solo
    # actualizan broker_agents, y sin este bloqueo podrían reactivar un canal justo
    # cuando se decide borrarlo. Orden canal -> agentes, el mismo que `unirse`.
    # Después el predicado completo se evalúa en una sentencia nueva (instantánea
    # nueva) y ve toda actividad ya confirmada.
    candidatos = await conn.fetch(
        """
        SELECT id FROM broker_channels c
        WHERE c.created_at <= statement_timestamp() - ($1::int * interval '1 second')
        FOR UPDATE SKIP LOCKED
        """,  # noqa: S608
        cfg.channel_cleanup_seconds,
    )
    ids = [r["id"] for r in candidatos]
    await conn.execute(
        "SELECT 1 FROM broker_agents WHERE channel_id = ANY($1::uuid[]) FOR UPDATE", ids
    )
    eliminados = _rows(
        await conn.execute(
            f"""
            DELETE FROM broker_channels c
            WHERE c.id = ANY($3::uuid[]) AND {_ABANDONADO_SQL}
            """,  # noqa: S608 (fragmento SQL fijo, valores parametrizados)
            cfg.channel_cleanup_seconds,
            cfg.presence_timeout_seconds,
            ids,
        )
    )
    return {
        "mensajes_caducados": cad["caducados"],
        "avisos_generados": cad["avisos"],
        "canales_eliminados": eliminados,
    }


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
