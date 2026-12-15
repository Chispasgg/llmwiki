"""Modo `canal`: convierte los eventos del broker en notificaciones de canal de Claude Code.

Contrato (research preview de Claude Code): un servidor MCP stdio que declara la
capacidad experimental `claude/channel` puede emitir `notifications/claude/channel`
con `{content, meta}`; Claude Code las muestra al agente como
`<channel source="enjambre" ...>content</channel>`, y cada clave de `meta` pasa a ser
un atributo de la etiqueta (solo se admiten claves con letras, dígitos y `_`).

Cómo se obtiene la sesión: la herramienta `unirse` recibe el `Context` de FastMCP y
la tarea de fondo emite a través de `ctx.session` (la `ServerSession` viva de la
conexión stdio). `send_notification` serializa cualquier modelo con `method`/`params`,
así que se usa el `Notification` genérico del SDK sin definir tipos propios.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import aclosing, suppress
from typing import Any

import httpx
from mcp import types

from escucha import EscuchaError, mensajes

logger = logging.getLogger("enjambre.canal")

CAPACIDAD_CANAL: dict[str, dict[str, Any]] = {"claude/channel": {}}
METODO_CANAL = "notifications/claude/channel"

# Campos del evento del broker que pasan a atributos de la etiqueta <channel>.
# Son literales válidos como identificador (letras, dígitos y `_`).
_CAMPOS_META = ("id", "de", "tipo", "canal", "en_respuesta_a")

INSTRUCCIONES_CANAL = (
    "Los mensajes de otros agentes llegan como etiquetas "
    '<channel source="enjambre" id=".." de=".." tipo=".." canal="..">. '
    "Procésalos y, cuando proceda, usa `acusar` con el `id` y `responder` "
    "(`message_id` = ese `id`, `para` = el valor de `de`)."
)

Emisor = Callable[[dict[str, Any]], Awaitable[None]]


def evento_a_params(evento: dict, canal: str | None = None) -> dict[str, Any]:
    """Params de `notifications/claude/channel` para un evento del broker.

    `content` es el cuerpo; `meta` lleva id, de, tipo, canal y, si lo hay,
    en_respuesta_a (todo str). `canal` rellena el canal si el evento no lo trae.
    """
    origen = {**evento, "canal": evento.get("canal") or canal}
    meta = {
        campo: str(origen[campo])
        for campo in _CAMPOS_META
        if origen.get(campo) not in (None, "")
    }
    return {"content": str(evento.get("body", "")), "meta": meta}


def crear_emisor(ctx) -> Emisor:
    """Emisor que envía la notificación por la sesión del `Context` de la herramienta.

    `ctx.session` se resuelve al emitir (no al crear el emisor): así no hace falta una
    sesión viva hasta que realmente llega un mensaje.
    """

    async def emitir(params: dict[str, Any]) -> None:
        notificacion = types.Notification[dict[str, Any], str](
            method=METODO_CANAL, params=params
        )
        await ctx.session.send_notification(notificacion)

    return emitir


class EntregaCanal:
    """Tarea de fondo que reenvía los mensajes del broker como notificaciones."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        espera_reconexion: float,
        stream_timeout: float,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self._client = client
        self._espera = espera_reconexion
        self._stream_timeout = stream_timeout
        self._sleep = sleep
        self._tarea: asyncio.Task | None = None

    @property
    def activa(self) -> bool:
        return self._tarea is not None and not self._tarea.done()

    async def iniciar(self, canal: str, agente: str, emitir: Emisor) -> None:
        # Una sola escucha por agente: la nueva sustituye a cualquier anterior.
        await self.detener()
        self._tarea = asyncio.create_task(self._bucle(canal, agente, emitir))

    async def detener(self) -> None:
        tarea, self._tarea = self._tarea, None
        if tarea is None:
            return
        tarea.cancel()
        with suppress(asyncio.CancelledError):
            await tarea

    async def _bucle(self, canal: str, agente: str, emitir: Emisor) -> None:
        entregados: set[str] = set()  # entrega al-menos-una-vez: se deduplica por id
        try:
            async with aclosing(
                mensajes(
                    self._client,
                    canal,
                    agente,
                    self._espera,
                    self._stream_timeout,
                    self._sleep,
                )
            ) as flujo:
                async for evento in flujo:
                    id_ = evento.get("id")
                    if id_:
                        if id_ in entregados:
                            continue
                        entregados.add(id_)
                    await emitir(evento_a_params(evento, canal))
        except EscuchaError as e:
            # stdout es el protocolo MCP: el diagnóstico va a stderr (logging).
            logger.error("modo canal detenido: %s", e)
        except Exception:
            logger.exception("modo canal detenido por un error inesperado")
