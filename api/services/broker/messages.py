"""Mensajes del broker: enviar, acusar, responder y consulta de pendientes.

Tipos: 'mensaje' (petición), 'acuse' (confirmación de lectura al emisor) y
'respuesta' (resultado al emisor). Entrega al-menos-una-vez: un mensaje vive en
la tabla hasta que su destinatario lo acusa o caduca.
"""

import uuid

from services.broker.channels import (
    BROKER_SYSTEM_SENDER,
    CanalNoEncontrado,
    _validate_name,
    agentes_presentes,
)
from services.broker.settings import get_settings

KIND_MENSAJE = "mensaje"
KIND_ACUSE = "acuse"
KIND_RESPUESTA = "respuesta"
KIND_CADUCADO = "caducado"

# Cuerpo estándar del acuse automático (contenido de protocolo, no configuración).
ACUSE_BODY = "leído"


class MensajeNoEncontrado(ValueError):
    """El mensaje no existe (ya acusado o caducado)."""


def _validate_body(body: str | None, max_bytes: int) -> str:
    if not isinstance(body, str) or not body.strip():
        raise ValueError("El cuerpo del mensaje es obligatorio")
    if len(body.encode("utf-8")) > max_bytes:
        raise ValueError(f"El cuerpo supera el máximo de {max_bytes} bytes")
    return body


def _validate_remitente(value: str) -> str:
    """Valida el emisor y rechaza el nombre reservado del sistema (defensa en
    profundidad: `unirse` ya impide que un agente lo use)."""
    value = _validate_name(value, "El emisor")
    if value.strip().casefold() == BROKER_SYSTEM_SENDER.casefold():
        raise ValueError(f"El remitente '{BROKER_SYSTEM_SENDER}' está reservado")
    return value


def _as_uuid(value, what: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"{what} no es un identificador válido") from None


async def _canal_id(db, channel_name: str):
    row = await db.fetchrow(
        "SELECT id FROM broker_channels WHERE name = $1", channel_name
    )
    if row is None:
        raise CanalNoEncontrado(f"El canal '{channel_name}' no existe")
    return row["id"]


async def _exigir_miembro(db, channel_id, nombre: str) -> None:
    row = await db.fetchrow(
        "SELECT 1 FROM broker_agents WHERE channel_id = $1 AND name = $2 "
        "AND left_at IS NULL",
        channel_id,
        nombre,
    )
    if row is None:
        raise ValueError(f"El agente '{nombre}' no es miembro del canal")


_INSERT_SQL = """
    INSERT INTO broker_messages
        (channel_id, from_agent, to_agent, body, kind, in_reply_to, expires_at)
    VALUES ($1, $2, $3, $4, $5, $6,
            statement_timestamp() + ($7::int * interval '1 second'))
    RETURNING id
"""


async def enviar(
    pool, channel_name: str, from_agent: str, to_agent: str, body: str
) -> uuid.UUID:
    channel_name = _validate_name(channel_name, "El nombre del canal")
    from_agent = _validate_remitente(from_agent)
    to_agent = _validate_name(to_agent, "El destinatario")
    cfg = await get_settings(pool)
    _validate_body(body, cfg.max_body_bytes)

    channel_id = await _canal_id(pool, channel_name)
    await _exigir_miembro(pool, channel_id, from_agent)
    if to_agent not in await agentes_presentes(pool, channel_id):
        raise ValueError(f"El destinatario '{to_agent}' no está presente en el canal")
    return await pool.fetchval(
        _INSERT_SQL,
        channel_id,
        from_agent,
        to_agent,
        body,
        KIND_MENSAJE,
        None,
        cfg.msg_expiry_seconds,
    )


async def acusar(pool, message_id, nombre: str) -> dict:
    """Borra el mensaje y, si era 'mensaje', deja un 'acuse' para el emisor."""
    message_id = _as_uuid(message_id, "El id del mensaje")
    nombre = _validate_name(nombre, "El nombre del agente")
    cfg = await get_settings(pool)

    async with pool.acquire() as conn:
        async with conn.transaction():
            msg = await conn.fetchrow(
                """
                SELECT m.channel_id, m.from_agent, m.to_agent, m.kind, c.name AS canal
                FROM broker_messages m JOIN broker_channels c ON c.id = m.channel_id
                WHERE m.id = $1 AND m.expires_at > statement_timestamp()
                FOR UPDATE OF m
                """,
                message_id,
            )
            if msg is None:
                raise MensajeNoEncontrado(
                    "El mensaje no existe (ya acusado o caducado)"
                )
            # Autorización en el servicio: solo el destinatario puede acusar.
            if msg["to_agent"] != nombre:
                raise PermissionError("Solo el destinatario puede acusar el mensaje")

            await conn.execute("DELETE FROM broker_messages WHERE id = $1", message_id)

            # Solo un 'mensaje' genera acuse: acusar acuses/respuestas crearía bucles.
            era_mensaje = msg["kind"] == KIND_MENSAJE
            acuse_id = None
            if era_mensaje:
                acuse_id = await conn.fetchval(
                    _INSERT_SQL,
                    msg["channel_id"],
                    nombre,
                    msg["from_agent"],
                    ACUSE_BODY,
                    KIND_ACUSE,
                    message_id,
                    cfg.msg_expiry_seconds,
                )
    return {
        "acuse_id": acuse_id,
        "emisor_original": msg["from_agent"],
        "canal": msg["canal"],
        "era_mensaje": era_mensaje,
    }


async def responder(
    pool, channel_name: str, from_agent: str, to_agent: str, in_reply_to, body: str
) -> uuid.UUID:
    """Respuesta al emisor original; no exige que el original siga vivo ni que
    el destinatario esté presente (persiste hasta que la acuse o caduque)."""
    channel_name = _validate_name(channel_name, "El nombre del canal")
    from_agent = _validate_remitente(from_agent)
    to_agent = _validate_name(to_agent, "El destinatario")
    in_reply_to = _as_uuid(in_reply_to, "in_reply_to")
    cfg = await get_settings(pool)
    _validate_body(body, cfg.max_body_bytes)

    channel_id = await _canal_id(pool, channel_name)
    await _exigir_miembro(pool, channel_id, from_agent)
    return await pool.fetchval(
        _INSERT_SQL,
        channel_id,
        from_agent,
        to_agent,
        body,
        KIND_RESPUESTA,
        in_reply_to,
        cfg.msg_expiry_seconds,
    )


async def mensajes_pendientes(pool, channel_id, agent_name: str) -> list[dict]:
    """Mensajes vivos y no caducados dirigidos a `agent_name`, en orden de llegada.

    Sin cursor `after_id`: los ids son UUID (no ordenables) y el mensaje del cursor
    puede haberse borrado al acusarlo; el SSE (T-005) deduplica por id.
    """
    agent_name = _validate_name(agent_name, "El nombre del agente")
    rows = await pool.fetch(
        """
        SELECT id, from_agent, to_agent, body, kind, in_reply_to, created_at
        FROM broker_messages
        WHERE channel_id = $1 AND to_agent = $2
          AND expires_at > statement_timestamp()
        ORDER BY created_at, id
        """,
        channel_id,
        agent_name,
    )
    return [dict(r) for r in rows]
