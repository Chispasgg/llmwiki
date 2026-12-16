"""Flujo SSE de un agente del broker, despertado por LISTEN/NOTIFY de Postgres.

El trigger de broker_messages emite NOTIFY en cada INSERT, de modo que funciona
con varios workers del API. La entrega es al-menos-una-vez: se deduplica por id
dentro de una misma conexión y el cliente debe tolerar repetidos entre conexiones.
"""

import asyncio
import json
import uuid

from services.broker.channels import CanalNoEncontrado, _validate_name
from services.broker.messages import _as_uuid, mensajes_pendientes
from services.broker.settings import get_settings

# Debe coincidir con el pg_notify del trigger (migración 027).
NOTIFY_CHANNEL = "broker_msg"

# Comentario SSE: mantiene viva la conexión y permite detectar clientes caídos.
HEARTBEAT = ": hb\n\n"


def format_event(msg: dict) -> str:
    """Evento SSE con id = id del mensaje (para Last-Event-ID)."""
    data = {
        "id": str(msg["id"]),
        "canal": msg["canal"],
        "de": msg["from_agent"],
        "para": msg["to_agent"],
        "tipo": msg["kind"],
        "en_respuesta_a": str(msg["in_reply_to"]) if msg["in_reply_to"] else None,
        "body": msg["body"],
        "created_at": msg["created_at"].isoformat(),
    }
    # json.dumps no emite saltos de línea crudos, así que cabe en un único `data:`.
    return f"id: {data['id']}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def _refrescar_escucha(pool, channel_id, agent_name, token) -> bool:
    """Refresca last_listen_at. False si otra escucha nos sustituyó o el agente salió
    (`salir` y una escucha nueva cambian listen_token)."""
    row = await pool.fetchrow(
        """
        UPDATE broker_agents SET last_listen_at = statement_timestamp()
        WHERE channel_id = $1 AND name = $2 AND listen_token = $3
        RETURNING 1
        """,
        channel_id,
        agent_name,
        token,
    )
    return row is not None


async def event_stream(
    pool, channel_name, agent_name, is_disconnected, last_event_id=None
):
    """Genera cadenas SSE para `agent_name`. `is_disconnected` es un callable async."""
    channel_name = _validate_name(channel_name, "El nombre del canal")
    agent_name = _validate_name(agent_name, "El nombre del agente")
    entregados: set[uuid.UUID] = set()
    if last_event_id:
        # El cliente ya recibió este evento: no se reenvía.
        entregados.add(_as_uuid(last_event_id, "Last-Event-ID"))

    channel = await pool.fetchrow(
        "SELECT id FROM broker_channels WHERE name = $1", channel_name
    )
    if channel is None:
        raise CanalNoEncontrado(f"El canal '{channel_name}' no existe")
    channel_id = channel["id"]

    # Una escucha activa por agente: el token nuevo invalida a la anterior, que
    # termina sola en su siguiente refresco.
    token = uuid.uuid4()
    row = await pool.fetchrow(
        """
        UPDATE broker_agents
           SET last_listen_at = statement_timestamp(), listen_token = $3
         WHERE channel_id = $1 AND name = $2 AND left_at IS NULL
        RETURNING 1
        """,
        channel_id,
        agent_name,
        token,
    )
    if row is None:
        raise ValueError(f"El agente '{agent_name}' no se ha unido al canal")

    wake = asyncio.Event()

    def on_notify(_conn, _pid, _channel, payload):
        # Solo despierta si el aviso es para este agente; no hace I/O (corre en el
        # bucle de asyncpg).
        try:
            data = json.loads(payload)
        except ValueError:
            return
        if (
            data.get("channel_id") == str(channel_id)
            and data.get("to_agent") == agent_name
        ):
            wake.set()

    async def nuevos():
        out = []
        for msg in await mensajes_pendientes(pool, channel_id, agent_name):
            if msg["id"] not in entregados:
                entregados.add(msg["id"])
                out.append(format_event({**msg, "canal": channel_name}))
        return out

    # Conexión dedicada y fuera de transacción para LISTEN.
    async with pool.acquire() as conn:
        await conn.add_listener(NOTIFY_CHANNEL, on_notify)
        try:
            # Con el listener ya registrado, lo insertado antes de leer los pendientes
            # se lee aquí y lo posterior despierta al bucle: no se pierde nada.
            eventos = await nuevos()
            # Si otra escucha nos sustituyó (o el agente salió) mientras registrábamos
            # el listener y leíamos, no se emite el lote: una sola escucha activa.
            if not await _refrescar_escucha(pool, channel_id, agent_name, token):
                return
            for event in eventos:
                yield event

            while True:
                heartbeat = (await get_settings(pool)).heartbeat_seconds
                try:
                    await asyncio.wait_for(wake.wait(), timeout=heartbeat)
                except asyncio.TimeoutError:
                    yield HEARTBEAT
                    if await is_disconnected():
                        return
                # clear() antes de leer: un NOTIFY durante la consulta vuelve a activarlo.
                wake.clear()
                if not await _refrescar_escucha(pool, channel_id, agent_name, token):
                    return
                for event in await nuevos():
                    yield event
        finally:
            await conn.remove_listener(NOTIFY_CHANNEL, on_notify)
