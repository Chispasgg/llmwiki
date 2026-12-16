"""Configuración del puente, leída del entorno al arrancar.

Es configuración por sesión (la fija el alias de arranque de cada agente), de ahí que
el entorno sea su sitio. No hay secretos: el broker no tiene autenticación.

Claves:
  ENJAMBRE_BROKER_URL    Base del broker (http/https). Por defecto http://127.0.0.1:1502.
  ENJAMBRE_NOMBRE        Nombre de sesión del agente. Sin valor por defecto.
  ENJAMBRE_ENTREGA       Modo de entrega: 'canal' o 'escucha'. Por defecto 'escucha'.
                         (Lo usan los modos de entrega; las herramientas no lo leen.)
  ENJAMBRE_CANAL         Canal por defecto de `unirse` cuando se llama sin canal. Opcional.
                         El resto de operaciones usan siempre el canal de la sesión.
  ENJAMBRE_HTTP_TIMEOUT  Timeout (s) de las peticiones HTTP al broker. Por defecto 10.
  ENJAMBRE_RECONEXION_SEGUNDOS
                         Espera (s) antes de reconectar el SSE de `escucha`. Por defecto 2.
  ENJAMBRE_CANAL_VENTANA_IDS
                         Ids recientes que recuerda el modo `canal` para no entregar dos
                         veces un mensaje repetido tras una reconexión. Entero >= 1.
                         Por defecto 1024.
  ENJAMBRE_STREAM_TIMEOUT
                         Segundos sin recibir NADA (ni latidos) tras los que `escucha`
                         da la conexión por muerta y reconecta. Debe superar el latido
                         del broker (20 s por defecto). Por defecto 90.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

ENTREGAS = ("canal", "escucha")

_DEFAULT_BROKER_URL = "http://127.0.0.1:1502"
_DEFAULT_ENTREGA = "escucha"
_DEFAULT_HTTP_TIMEOUT = "10"
_DEFAULT_RECONEXION = "2"
_DEFAULT_STREAM_TIMEOUT = "90"
_DEFAULT_VENTANA_IDS = "1024"


class ConfigError(ValueError):
    """Configuración inválida: el puente no arranca."""


@dataclass(frozen=True)
class PuenteConfig:
    broker_url: str
    nombre: str | None
    entrega: str
    canal: str | None
    http_timeout: float
    reconexion_segundos: float
    stream_timeout: float
    ventana_ids: int


def _vacio_a_none(valor: str | None) -> str | None:
    valor = (valor or "").strip()
    return valor or None


def _segundos(env: Mapping[str, str], clave: str, defecto: str) -> float:
    bruto = (env.get(clave) or defecto).strip()
    try:
        valor = float(bruto)
    except ValueError:
        raise ConfigError(f"{clave} no es un número: {bruto!r}") from None
    if not (math.isfinite(valor) and valor > 0):
        raise ConfigError(f"{clave} debe ser finito y mayor que 0")
    return valor


def _entero_positivo(env: Mapping[str, str], clave: str, defecto: str) -> int:
    bruto = (env.get(clave) or defecto).strip()
    try:
        valor = int(bruto)
    except ValueError:
        raise ConfigError(f"{clave} no es un entero: {bruto!r}") from None
    if valor < 1:
        raise ConfigError(f"{clave} debe ser un entero mayor o igual que 1")
    return valor


def load_config(env: Mapping[str, str]) -> PuenteConfig:
    """Lee y valida la configuración; falla rápido ante valores inválidos."""
    broker_url = (env.get("ENJAMBRE_BROKER_URL") or _DEFAULT_BROKER_URL).strip()
    try:
        partes = urlsplit(broker_url)
        # Con host de verdad (`localhost:1503` se parsea con esquema `localhost` y sin
        # netloc; `http://:80` tiene netloc pero no host) y puerto numérico: una URL
        # estructuralmente inválida debe fallar al arrancar, no reintentarse sin fin.
        valida = (
            partes.scheme in ("http", "https")
            and bool(partes.hostname)
            and partes.port != 0
        )
    except ValueError:  # su mensaje puede incluir el netloc (con credenciales)
        valida = False
    if not valida:
        # No se reproduce el valor: una URL con credenciales pegada por error acabaría
        # en stderr.
        raise ConfigError(
            "ENJAMBRE_BROKER_URL debe ser una URL http(s) con host"
        ) from None

    entrega = (env.get("ENJAMBRE_ENTREGA") or _DEFAULT_ENTREGA).strip()
    if entrega not in ENTREGAS:
        raise ConfigError(
            f"ENJAMBRE_ENTREGA debe ser uno de {', '.join(ENTREGAS)}: {entrega!r}"
        )

    timeout = _segundos(env, "ENJAMBRE_HTTP_TIMEOUT", _DEFAULT_HTTP_TIMEOUT)
    reconexion = _segundos(env, "ENJAMBRE_RECONEXION_SEGUNDOS", _DEFAULT_RECONEXION)
    stream_timeout = _segundos(env, "ENJAMBRE_STREAM_TIMEOUT", _DEFAULT_STREAM_TIMEOUT)

    return PuenteConfig(
        broker_url=broker_url.rstrip("/"),
        nombre=_vacio_a_none(env.get("ENJAMBRE_NOMBRE")),
        entrega=entrega,
        canal=_vacio_a_none(env.get("ENJAMBRE_CANAL")),
        http_timeout=timeout,
        reconexion_segundos=reconexion,
        stream_timeout=stream_timeout,
        ventana_ids=_entero_positivo(
            env, "ENJAMBRE_CANAL_VENTANA_IDS", _DEFAULT_VENTANA_IDS
        ),
    )
