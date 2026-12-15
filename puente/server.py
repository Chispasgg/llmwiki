"""Servidor MCP stdio del puente: 7 herramientas que llaman al broker.

Mantiene en memoria el estado de la sesión (canal y nombre efectivo tras `unirse`)
para que enviar/acusar/responder usen «mi nombre» y el canal actual por defecto.
"""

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

    def mi_nombre() -> str:
        if not sesion.nombre:
            raise ValueError("Aún no te has unido a ningún canal: usa `unirse` primero")
        return sesion.nombre

    def canal_efectivo(canal: str | None) -> str:
        elegido = canal or sesion.canal or config.canal
        if not elegido:
            raise ValueError(
                "Indica el canal, únete a uno con `unirse` o define ENJAMBRE_CANAL"
            )
        return elegido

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
    async def unirse(canal: str, nombre: str | None = None) -> dict:
        """Te une a un canal existente con tu nombre de sesión.

        `nombre` es opcional si el puente tiene ENJAMBRE_NOMBRE. Si ya hay alguien
        presente con ese nombre, el broker te asigna un sufijo (`nombre-2`): el
        devuelto en `nombre_asignado` es el que debes considerar tuyo.
        """
        elegido = nombre or config.nombre
        if not elegido:
            raise ValueError("Indica `nombre` o define ENJAMBRE_NOMBRE")
        asignado = await broker.unirse(canal, elegido)
        sesion.canal, sesion.nombre = canal, asignado
        return {"canal": canal, "nombre_asignado": asignado}

    @mcp.tool()
    async def salir(canal: str | None = None) -> dict:
        """Sale del canal indicado (por defecto, el actual)."""
        destino = canal_efectivo(canal)
        await broker.salir(destino, mi_nombre())
        if sesion.canal == destino:
            sesion.canal = sesion.nombre = None
        return {"canal": destino, "salido": True}

    @mcp.tool()
    async def enviar(para: str, body: str, canal: str | None = None) -> dict:
        """Envía un mensaje al agente `para` (debe estar presente en el canal).

        Devuelve el `id` del mensaje. La respuesta o el acuse te llegan por tu escucha.
        """
        id_ = await broker.enviar(canal_efectivo(canal), mi_nombre(), para, body)
        return {"id": id_}

    @mcp.tool()
    async def acusar(message_id: str) -> dict:
        """Acusa recibo de un mensaje que te enviaron: se borra y el emisor recibe un acuse.

        Devuelve `emisor_original` y `canal`: úsalos para `responder` después.
        """
        return await broker.acusar(message_id, mi_nombre())

    @mcp.tool()
    async def responder(
        message_id: str, para: str, body: str, canal: str | None = None
    ) -> dict:
        """Envía el resultado de un mensaje a su emisor (`para`), ligado a `message_id`.

        Puede hacerse aunque ya hayas acusado el mensaje original.
        """
        id_ = await broker.responder(
            canal_efectivo(canal), mi_nombre(), para, message_id, body
        )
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
