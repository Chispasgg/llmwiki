"""Modo `escucha`: espera el primer mensaje del broker, lo imprime y termina.

Comando (uno por agente y canal; el agente lo relanza tras procesar cada mensaje):

    uv run python escucha.py [--canal CANAL] [--agente NOMBRE]

Contrato de salida:
  - stdout: SOLO el primer mensaje real (con el recordatorio de relanzar la escucha).
    Eso es lo que despierta al agente, así que nada más se imprime ahí: ni latidos,
    ni reconexiones, ni progreso.
  - stderr: diagnósticos y errores irrecuperables (exit != 0).
  - Una caída transitoria (red, 5xx, flujo cortado) reconecta en silencio con
    `Last-Event-ID`; una respuesta 4xx del broker es irrecuperable.
"""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing

import httpx

from config import ConfigError, PuenteConfig, load_config
from sse import eventos_sse

RUTA_STREAM = "/v1/broker/stream"

EXIT_OK = 0
EXIT_ERROR = 1  # error irrecuperable del broker
EXIT_USO = 2  # configuración o argumentos inválidos
EXIT_INTERRUPCION = 130  # convención de shell para Ctrl-C


class EscuchaError(Exception):
    """Error irrecuperable: reintentar no lo arreglaría."""


def formatear_mensaje(canal: str, agente: str, m: dict) -> str:
    """Texto legible para el agente, con el recordatorio de relanzar la escucha."""
    cuerpo = str(m.get("body", ""))
    sangrado = "\n".join(f"  {linea}" for linea in cuerpo.splitlines() or [""])
    return (
        f"[enjambre] Nuevo mensaje en '{canal}' para '{agente}':\n"
        f"  de: {m.get('de', '?')}  tipo: {m.get('tipo', '?')}  id: {m.get('id', '?')}"
        f"  en_respuesta_a: {m.get('en_respuesta_a') or '-'}\n"
        f"{sangrado}\n"
        "Procesa este mensaje (acusa/responde con las herramientas del puente) y "
        "RELANZA la escucha en segundo plano para recibir el siguiente."
    )


def _detalle(resp: httpx.Response, cuerpo: bytes) -> str:
    try:
        detalle = json.loads(cuerpo).get("detail")
    except (ValueError, AttributeError):
        detalle = None
    return str(detalle) if detalle else (resp.reason_phrase or "error")


async def mensajes(
    client: httpx.AsyncClient,
    canal: str,
    agente: str,
    espera_reconexion: float,
    stream_timeout: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> AsyncIterator[dict]:
    """Genera cada evento de datos del broker; reconecta mientras el consumidor siga.

    No imprime nada (el silencio es estructural). Lanza `EscuchaError` ante un
    rechazo irrecuperable del broker (4xx, 3xx). Lo comparten el modo `escucha`
    (primer mensaje) y el modo `canal` (todos).
    """
    ultimo_id: str | None = None
    while True:
        cabeceras = {"Last-Event-ID": ultimo_id} if ultimo_id else {}
        try:
            async with client.stream(
                "GET",
                RUTA_STREAM,
                params={"canal": canal, "agente": agente},
                headers=cabeceras,
                # Sin datos (ni latidos) durante este plazo la conexión se da por muerta.
                timeout=httpx.Timeout(stream_timeout),
            ) as resp:
                if 400 <= resp.status_code < 500 or 300 <= resp.status_code < 400:
                    cuerpo = await resp.aread()
                    raise EscuchaError(
                        f"Broker {resp.status_code}: {_detalle(resp, cuerpo)}"
                    )
                if resp.status_code >= 500 or not 200 <= resp.status_code < 300:
                    raise httpx.TransportError("respuesta no válida")  # reintentable
                async for evento in eventos_sse(resp.aiter_lines()):
                    if evento.id:
                        ultimo_id = evento.id
                    if evento.data is None:
                        continue
                    try:
                        datos = json.loads(evento.data)
                    except ValueError:
                        datos = None
                    # Un `data:` que no es el JSON esperado se entrega tal cual.
                    yield datos if isinstance(datos, dict) else {"body": evento.data}
        except (httpx.TransportError, httpx.DecodingError, UnicodeDecodeError):
            # Caída transitoria (red, timeouts) o flujo ilegible (Content-Encoding
            # corrupto, bytes no UTF-8): se reconecta, sin traceback.
            pass
        await sleep(espera_reconexion)


async def esperar_mensaje(
    client: httpx.AsyncClient,
    canal: str,
    agente: str,
    espera_reconexion: float,
    stream_timeout: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict:
    """Devuelve el primer evento de datos del broker (reconectando hasta que llegue)."""
    # aclosing: al volver con el primer mensaje se cierra la conexión SSE de inmediato.
    async with aclosing(
        mensajes(client, canal, agente, espera_reconexion, stream_timeout, sleep)
    ) as flujo:
        async for mensaje in flujo:
            return mensaje
    raise AssertionError(
        "el flujo de mensajes no termina por sí solo"
    )  # pragma: no cover


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Espera el primer mensaje del broker y termina."
    )
    p.add_argument("--canal", help="Canal (por defecto ENJAMBRE_CANAL)")
    p.add_argument("--agente", help="Nombre del agente (por defecto ENJAMBRE_NOMBRE)")
    return p.parse_args(argv)


async def ejecutar(
    argv: list[str] | None,
    env: Mapping[str, str],
    client: httpx.AsyncClient | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> int:
    """Lógica del comando; devuelve el código de salida. `client` es inyectable."""
    try:
        args = _parse_args(argv)
        config: PuenteConfig = load_config(env)
    except ConfigError as e:
        print(f"escucha: {e}", file=sys.stderr)
        return EXIT_USO
    canal = (args.canal or "").strip() or config.canal
    agente = (args.agente or "").strip() or config.nombre
    if not canal or not agente:
        print(
            "escucha: indica --canal y --agente (o ENJAMBRE_CANAL y ENJAMBRE_NOMBRE)",
            file=sys.stderr,
        )
        return EXIT_USO

    propio = client is None
    http = client or httpx.AsyncClient(
        base_url=config.broker_url, timeout=config.http_timeout
    )
    try:
        mensaje = await esperar_mensaje(
            http,
            canal,
            agente,
            config.reconexion_segundos,
            config.stream_timeout,
            sleep,
        )
    except EscuchaError as e:
        print(f"escucha: {e}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        if propio:
            await http.aclose()
    print(formatear_mensaje(canal, agente, mensaje), flush=True)
    return EXIT_OK


def main() -> None:
    try:
        sys.exit(asyncio.run(ejecutar(sys.argv[1:], os.environ)))
    except KeyboardInterrupt:
        sys.exit(EXIT_INTERRUPCION)


if __name__ == "__main__":
    main()
