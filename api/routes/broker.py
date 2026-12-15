"""Rutas del broker de mensajería entre agentes (hosted).

Sin autenticación por decisión expresa (uso en LAN); el acceso se restringe con el
guard `solo_lan`, aplicado a todo el router. La lógica vive en services/broker/.
"""

import ipaddress
import uuid
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, StrictStr

from services.broker import channels, messages
from services.broker.channels import CanalNoEncontrado
from services.broker.messages import MensajeNoEncontrado
from services.broker.stream import event_stream

HTTP_NOT_FOUND = 404
HTTP_FORBIDDEN = 403
HTTP_UNPROCESSABLE = 422
HTTP_NO_CONTENT = 204


# ── Guard LAN ────────────────────────────────────────────────────────────────


def _es_lan(valor: str) -> bool:
    try:
        ip = ipaddress.ip_address(valor.strip())
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local


def ips_del_request(request: Request) -> list[str]:
    """Todas las IPs que declara el request: cadena X-Forwarded-For, X-Real-IP y peer."""
    ips: list[str] = []
    xff = request.headers.get("x-forwarded-for")
    if xff:
        ips.extend(p.strip() for p in xff.split(","))
    xri = request.headers.get("x-real-ip")
    if xri:
        ips.append(xri.strip())
    if request.client:
        ips.append(request.client.host)
    return ips


async def solo_lan(request: Request) -> None:
    """403 si alguna IP declarada no es privada/loopback/link-local, o si no hay ninguna.

    Se exige que TODAS las IPs de la cadena sean de LAN (no solo la primera): la
    primera entrada de X-Forwarded-For la controla el cliente, mientras que el
    proxy añade al final la IP pública real, que así no se puede ocultar.
    """
    ips = ips_del_request(request)
    if not ips or not all(_es_lan(i) for i in ips):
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


@router.get("/stream", summary="Escucha SSE de un agente")
async def stream(request: Request, canal: str, agente: str):
    pool = request.app.state.pool
    last_event_id = request.headers.get("last-event-id")
    with _http_errors():
        # Tras enviar las cabeceras ya no se puede cambiar el estado HTTP: los
        # errores previsibles se resuelven antes de abrir el flujo.
        await channels.comprobar_miembro(pool, canal, agente)
        if last_event_id:
            uuid.UUID(last_event_id)  # ValueError -> 422
    return StreamingResponse(
        event_stream(
            pool, canal, agente, request.is_disconnected, last_event_id=last_event_id
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # Desactiva el buffering de nginx: sin esto los eventos no llegan en vivo.
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
