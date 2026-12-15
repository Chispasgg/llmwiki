"""Rutas del broker de mensajería entre agentes (hosted).

Sin autenticación por decisión expresa (uso en LAN); el acceso se restringe con el
guard `solo_lan`, aplicado a todo el router. La lógica vive en services/broker/.
"""

import ipaddress
import uuid
from contextlib import contextmanager
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr

from config import settings
from deps import require_superadmin
from services.broker import channels, messages
from services.broker.channels import CanalNoEncontrado
from services.broker.messages import MensajeNoEncontrado
from services.broker.settings import get_settings, update_settings
from services.broker.stream import event_stream

HTTP_NOT_FOUND = 404
HTTP_FORBIDDEN = 403
HTTP_UNPROCESSABLE = 422
HTTP_UNAVAILABLE = 503
HTTP_NO_CONTENT = 204


# ── Guard LAN ────────────────────────────────────────────────────────────────


def _es_lan_ip(ip) -> bool:
    return ip.is_private or ip.is_loopback or ip.is_link_local


def _es_lan(valor: str) -> bool:
    ip = _parse_ip(valor)
    return ip is not None and _es_lan_ip(ip)


_MAPPED_V4_PREFIX = 96  # ::ffff:0:0/96 es el espacio IPv4-mapped


def _normalizar_red(red):
    """Lleva una red IPv4-mapped (::ffff:a.b.c.d/N, N >= 96) a su red IPv4, igual que
    `_parse_ip` hace con las IPs: ambos lados deben compararse en forma canónica."""
    if (
        red.version == 6
        and red.prefixlen >= _MAPPED_V4_PREFIX
        and red.network_address.ipv4_mapped
    ):
        return ipaddress.ip_network(
            f"{red.network_address.ipv4_mapped}/{red.prefixlen - _MAPPED_V4_PREFIX}"
        )
    return red


def _redes_de_confianza() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    return [
        _normalizar_red(ipaddress.ip_network(e, strict=False))
        for e in settings.BROKER_TRUSTED_PROXIES
    ]


def _parse_ip(valor: str):
    try:
        ip = ipaddress.ip_address(valor.strip())
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip


def _en_redes(ip, redes) -> bool:
    return any(ip.version == r.version and ip in r for r in redes)


def cliente_efectivo(request: Request):
    """IP del cliente real, o None si no se puede determinar con fiabilidad.

    Las cabeceras de reenvío las controla el cliente, así que solo se leen si el peer
    TCP directo es un proxy de confianza configurado; entonces el cliente es la IP
    más a la derecha de X-Forwarded-For que no sea ella misma un proxy de confianza
    (lo que añaden los proxies propios no es falsificable por el cliente).
    """
    if request.client is None:
        return None
    peer = _parse_ip(request.client.host)
    if peer is None:
        return None
    redes = _redes_de_confianza()
    if not _en_redes(peer, redes):
        return peer
    cadena = [
        tok
        for header in request.headers.getlist("x-forwarded-for")
        for tok in header.split(",")
    ]
    for tok in reversed(cadena):
        ip = _parse_ip(tok)
        if ip is None:
            return None  # entrada ilegible en la cadena: no se adivina
        if not _en_redes(ip, redes):
            return ip
    return None


async def solo_lan(request: Request) -> None:
    """403 salvo que el cliente efectivo sea privado, loopback o link-local."""
    ip = cliente_efectivo(request)
    if ip is None or not _es_lan_ip(ip):
        raise HTTPException(HTTP_FORBIDDEN, "Broker solo accesible desde la LAN")


router = APIRouter(
    prefix="/v1/broker", tags=["broker"], dependencies=[Depends(solo_lan)]
)


# ── Modelos de entrada (estrictos) ───────────────────────────────────────────


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CanalIn(_Body):
    name: StrictStr


class AgenteIn(_Body):
    canal: StrictStr
    nombre: StrictStr


class MensajeIn(_Body):
    canal: StrictStr
    de: StrictStr
    para: StrictStr
    body: StrictStr


class AckIn(_Body):
    nombre: StrictStr


# ── Mapeo de excepciones del dominio a HTTP ──────────────────────────────────


@contextmanager
def _http_errors():
    try:
        yield
    except (CanalNoEncontrado, MensajeNoEncontrado) as e:
        raise HTTPException(HTTP_NOT_FOUND, str(e)) from e
    except PermissionError as e:
        raise HTTPException(HTTP_FORBIDDEN, str(e)) from e
    except ValueError as e:  # el resto: entrada inválida o regla de negocio
        raise HTTPException(HTTP_UNPROCESSABLE, str(e)) from e


# ── Endpoints ────────────────────────────────────────────────────────────────


@router.get("/channels", summary="Listar canales con sus agentes presentes")
async def listar_canales(request: Request):
    with _http_errors():
        canales = await channels.listar_canales(request.app.state.pool)
    return [{**c, "id": str(c["id"])} for c in canales]


@router.post("/channels", summary="Crear canal (idempotente)")
async def crear_canal(body: CanalIn, request: Request):
    with _http_errors():
        c = await channels.crear_canal(request.app.state.pool, body.name)
    return {"id": str(c["id"]), "name": c["name"]}


@router.post("/join", summary="Unirse a un canal")
async def unirse(body: AgenteIn, request: Request):
    with _http_errors():
        nombre = await channels.unirse(request.app.state.pool, body.canal, body.nombre)
    return {"nombre_asignado": nombre}


@router.post(
    "/leave",
    summary="Salir de un canal",
    status_code=HTTP_NO_CONTENT,
    response_class=Response,
)
async def salir(body: AgenteIn, request: Request):
    with _http_errors():
        await channels.salir(request.app.state.pool, body.canal, body.nombre)
    return Response(status_code=HTTP_NO_CONTENT)


@router.post("/messages", summary="Enviar un mensaje")
async def enviar(body: MensajeIn, request: Request):
    with _http_errors():
        mid = await messages.enviar(
            request.app.state.pool, body.canal, body.de, body.para, body.body
        )
    return {"id": str(mid)}


@router.post("/messages/{message_id}/ack", summary="Acusar un mensaje")
async def acusar(message_id: uuid.UUID, body: AckIn, request: Request):
    with _http_errors():
        res = await messages.acusar(request.app.state.pool, message_id, body.nombre)
    return {
        **res,
        "acuse_id": str(res["acuse_id"]) if res["acuse_id"] else None,
    }


@router.post("/messages/{message_id}/reply", summary="Responder a un mensaje")
async def responder(message_id: uuid.UUID, body: MensajeIn, request: Request):
    with _http_errors():
        mid = await messages.responder(
            request.app.state.pool,
            body.canal,
            body.de,
            body.para,
            message_id,
            body.body,
        )
    return {"id": str(mid)}


async def _exigir_capacidad_de_escucha(broker_pool) -> None:
    """503 si el pool dedicado no puede dar otra escucha (best-effort).

    Cada escucha retiene una conexión y además necesita otra libre para sus
    consultas, así que la última conexión no se concede. Hay una ventana mínima
    entre este chequeo y la adquisición real; el aislamiento del pool de la wiki es
    firme igualmente.
    """
    try:
        async with broker_pool.acquire(timeout=settings.BROKER_STREAM_ACQUIRE_TIMEOUT):
            # Con nuestra conexión ya contada: si ocupa el último hueco, no hay holgura.
            sin_holgura = (
                broker_pool.get_size() - broker_pool.get_idle_size()
                >= broker_pool.get_max_size()
            )
    except TimeoutError:
        sin_holgura = True
    if sin_holgura:
        raise HTTPException(
            HTTP_UNAVAILABLE, "Broker: demasiadas escuchas activas, reintenta"
        )


@router.get("/stream", summary="Escucha SSE de un agente")
async def stream(request: Request, canal: str, agente: str):
    pool = request.app.state.pool
    broker_pool = request.app.state.broker_pool
    last_event_id = request.headers.get("last-event-id")
    # Primero la capacidad, con el pool de escuchas: una avalancha de aperturas se
    # rechaza con 503 sin gastar conexiones del pool principal de la wiki.
    await _exigir_capacidad_de_escucha(broker_pool)
    with _http_errors():
        # Tras enviar las cabeceras ya no se puede cambiar el estado HTTP: los
        # errores previsibles se resuelven antes de abrir el flujo. La precomprobación
        # usa el pool principal para no gastar conexiones del pool de escuchas.
        await channels.comprobar_miembro(pool, canal, agente)
        if last_event_id:
            uuid.UUID(last_event_id)  # ValueError -> 422
    return StreamingResponse(
        event_stream(
            broker_pool,
            canal,
            agente,
            request.is_disconnected,
            last_event_id=last_event_id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # Desactiva el buffering de nginx: sin esto los eventos no llegan en vivo.
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# ── Administración de settings (superadmin, vía web: NO bajo el guard LAN) ───

admin_router = APIRouter(
    prefix="/v1/broker",
    tags=["broker-admin"],
    dependencies=[Depends(require_superadmin)],
)


class SettingsIn(_Body):
    """Actualización parcial: solo se persisten los campos enviados."""

    msg_expiry_seconds: StrictInt = None
    channel_cleanup_seconds: StrictInt = None
    presence_timeout_seconds: StrictInt = None
    heartbeat_seconds: StrictInt = None
    max_body_bytes: StrictInt = None


@admin_router.get("/settings", summary="Settings del broker (valor efectivo)")
async def leer_settings(request: Request):
    return asdict(await get_settings(request.app.state.pool))


@admin_router.put("/settings", summary="Actualizar settings del broker en caliente")
async def actualizar_settings(body: SettingsIn, request: Request):
    # Sin campos enviados devuelve el estado actual (update_settings no hace UPDATE).
    campos = body.model_dump(exclude_unset=True)
    with _http_errors():
        nuevos = await update_settings(request.app.state.pool, **campos)
    return asdict(nuevos)
