"""Servidor MCP stdio del puente: 7 herramientas que llaman al broker.

Mantiene en memoria el estado de la sesión (canal y nombre efectivo tras `unirse`)
para que enviar/acusar/responder usen «mi nombre» y el canal actual por defecto.
"""

import asyncio
import logging
import os
from dataclasses import dataclass

from mcp.server.fastmcp import FastMCP

from broker_client import BrokerClient
from config import PuenteConfig, load_config

logger = logging.getLogger("enjambre.puente")


@dataclass
class Sesion:
    canal: str | None = None
    nombre: str | None = None


def build_server(config: PuenteConfig, broker: BrokerClient) -> FastMCP:
    """Construye el servidor con el broker inyectado (frontera I/O)."""
    mcp = FastMCP("enjambre")
    sesion = Sesion()
    # Serializa unirse/salir: sin él, dos llamadas concurrentes pasarían las
    # comprobaciones antes de que el broker responda a la primera y se pisarían.
    lock = asyncio.Lock()

    def membresia(canal: str | None = None) -> tuple[str, str]:
        """(canal, nombre) de la única membresía de la sesión.

        El puente gestiona UNA membresía: operar con el nombre de un canal en otro
        sería actuar con la identidad equivocada, así que un `canal` explícito debe
        coincidir con el de la sesión.
        """
        if not sesion.canal or not sesion.nombre:
            raise ValueError("Aún no te has unido a ningún canal: usa `unirse` primero")
        canal = (canal or "").strip()  # en blanco = usar el de la sesión
        if canal and canal != sesion.canal:
            raise ValueError(
                f"Estás unido a '{sesion.canal}', no a '{canal}': "
                "usa `salir` y luego `unirse` para cambiar de canal"
            )
        return sesion.canal, sesion.nombre

    @mcp.tool()
    async def listar_canales() -> list[dict]:
        """Lista los canales del broker con los agentes presentes en cada uno.

        Úsalo antes de unirte para ver qué canales existen y quién hay.
        """
        return await broker.listar_canales()

    @mcp.tool()
    async def crear_canal(name: str) -> dict:
        """Crea un canal (si ya existe, devuelve el existente). Después usa `unirse`."""
        return await broker.crear_canal(name)

    @mcp.tool()
    async def unirse(canal: str | None = None, nombre: str | None = None) -> dict:
        """Te une a un canal existente con tu nombre de sesión.

        Solo puedes estar en un canal a la vez: para cambiar, usa `salir` antes.
        Volver a unirte al mismo canal es inocuo: no cambia tu nombre. `canal` es opcional si el puente
        tiene ENJAMBRE_CANAL; `nombre` lo es si tiene ENJAMBRE_NOMBRE. Si ya hay
        alguien presente con ese nombre, el broker te asigna un sufijo (`nombre-2`):
        el devuelto en `nombre_asignado` es el que debes considerar tuyo.
        """
        destino = (canal or "").strip() or config.canal
        if not destino:
            raise ValueError("Indica `canal` o define ENJAMBRE_CANAL")
        async with lock:
            if sesion.canal == destino:
                # Ya estás en este canal: llamar de nuevo al broker te vería presente y
                # te asignaría otro nombre (`ana-2`), cambiando tu identidad.
                return {"canal": sesion.canal, "nombre_asignado": sesion.nombre}
            # strip ANTES de la precedencia: un nombre de solo espacios cuenta como ausente.
            elegido = (nombre or "").strip() or config.nombre
            if not elegido:
                raise ValueError("Indica `nombre` o define ENJAMBRE_NOMBRE")
            if sesion.canal:
                raise ValueError(
                    f"Ya estás unido a '{sesion.canal}': usa `salir` primero"
                )
            asignado = await broker.unirse(destino, elegido)
            sesion.canal, sesion.nombre = destino, asignado
            return {"canal": destino, "nombre_asignado": asignado}

    @mcp.tool()
    async def salir() -> dict:
        """Sale del canal al que estás unido."""
        async with lock:
            canal, nombre = membresia()
            await broker.salir(canal, nombre)
            sesion.canal = sesion.nombre = None
            return {"canal": canal, "salido": True}

    @mcp.tool()
    async def enviar(para: str, body: str, canal: str | None = None) -> dict:
        """Envía un mensaje al agente `para` (debe estar presente en tu canal).

        `canal` es opcional y, si se indica, debe ser aquel al que estás unido.
        Devuelve el `id` del mensaje. La respuesta o el acuse te llegan por tu escucha.
        """
        destino, mi_nombre = membresia(canal)
        return {"id": await broker.enviar(destino, mi_nombre, para, body)}

    @mcp.tool()
    async def acusar(message_id: str) -> dict:
        """Acusa recibo de un mensaje que te enviaron: se borra y el emisor recibe un acuse.

        Devuelve `emisor_original` y `canal`: úsalos para `responder` después.
        """
        _, mi_nombre = membresia()
        return await broker.acusar(message_id, mi_nombre)

    @mcp.tool()
    async def responder(
        message_id: str, para: str, body: str, canal: str | None = None
    ) -> dict:
        """Envía el resultado de un mensaje a su emisor (`para`), ligado a `message_id`.

        Puede hacerse aunque ya hayas acusado el mensaje original. `canal` es opcional
        y, si se indica, debe ser aquel al que estás unido.
        """
        destino, mi_nombre = membresia(canal)
        id_ = await broker.responder(destino, mi_nombre, para, message_id, body)
        return {"id": id_}

    return mcp


def main() -> None:
    # stdout es el canal del protocolo MCP: los logs van a stderr.
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    config = load_config(os.environ)
    broker = BrokerClient(config.broker_url, config.http_timeout)
    build_server(config, broker).run(transport="stdio")


if __name__ == "__main__":
    main()
