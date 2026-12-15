"""Tests de api/routes/broker.py sin BD: servicios simulados, app mínima."""

import uuid

import httpx
import pytest
from fastapi import FastAPI
from routes import broker as broker_routes
from services.broker.channels import CanalNoEncontrado
from services.broker.messages import MensajeNoEncontrado

LAN = ("127.0.0.1", 50000)


def _client(peer=LAN, headers=None):
    app = FastAPI()
    app.include_router(broker_routes.router)
    app.state.pool = object()
    transport = httpx.ASGITransport(app=app, client=peer)
    return httpx.AsyncClient(transport=transport, base_url="http://t", headers=headers)


# ── Guard LAN ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "valor,esperado",
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("10.1.2.3", True),
        ("192.168.1.5", True),
        ("172.18.0.1", True),
        ("169.254.1.1", True),
        ("::ffff:10.0.0.1", True),
        ("8.8.8.8", False),
        ("::ffff:8.8.8.8", False),
        ("2001:4860:4860::8888", False),
        ("no-es-ip", False),
        ("", False),
    ],
)
def test_es_lan(valor, esperado):
    assert broker_routes._es_lan(valor) is esperado


@pytest.fixture
def lista_vacia(monkeypatch):
    async def fake(pool):
        return []

    monkeypatch.setattr(broker_routes.channels, "listar_canales", fake)


async def test_guard_permite_loopback_y_privada(lista_vacia):
    for peer in (("127.0.0.1", 1), ("192.168.1.20", 1), ("172.18.0.1", 1)):
        async with _client(peer) as c:
            assert (await c.get("/v1/broker/channels")).status_code == 200


async def test_guard_deniega_ip_publica(lista_vacia):
    async with _client(("8.8.8.8", 1)) as c:
        r = await c.get("/v1/broker/channels")
    assert r.status_code == 403 and "LAN" in r.json()["detail"]


async def test_guard_deniega_sin_ip(lista_vacia):
    async with _client(peer=None) as c:
        assert (await c.get("/v1/broker/channels")).status_code == 403


async def test_guard_deniega_ip_publica_detras_de_proxy(lista_vacia):
    # Peer privado (gateway/nginx) pero el cliente real es público.
    for h in (
        {"x-forwarded-for": "8.8.8.8"},
        {"x-real-ip": "8.8.8.8"},
        # Cliente que falsea una IP privada al principio: el proxy añade la real al final.
        {"x-forwarded-for": "10.0.0.5, 8.8.8.8"},
    ):
        async with _client(headers=h) as c:
            assert (await c.get("/v1/broker/channels")).status_code == 403, h


async def test_guard_permite_cadena_proxy_toda_lan(lista_vacia):
    async with _client(headers={"x-forwarded-for": "192.168.1.9, 172.18.0.2"}) as c:
        assert (await c.get("/v1/broker/channels")).status_code == 200


async def test_guard_cubre_todos_los_endpoints():
    rutas = [r for r in broker_routes.router.routes]
    assert rutas and all(
        any(d.call is broker_routes.solo_lan for d in r.dependant.dependencies)
        for r in rutas
    )
    async with _client(("8.8.8.8", 1)) as c:
        assert (await c.get("/v1/broker/stream?canal=a&agente=b")).status_code == 403
        assert (
            await c.post("/v1/broker/join", json={})
        ).status_code == 403  # antes que 422


# ── Mapeo de errores ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "exc,status",
    [
        (CanalNoEncontrado("x"), 404),
        (MensajeNoEncontrado("x"), 404),
        (PermissionError("x"), 403),
        (ValueError("detalle claro"), 422),
    ],
)
async def test_mapeo_de_excepciones(monkeypatch, exc, status):
    async def falla(*a, **k):
        raise exc

    monkeypatch.setattr(broker_routes.channels, "unirse", falla)
    async with _client() as c:
        r = await c.post("/v1/broker/join", json={"canal": "p", "nombre": "a"})
    assert r.status_code == status
    assert r.json()["detail"] == str(exc)


async def test_acusar_mapea_permiso_y_no_encontrado(monkeypatch):
    async def sin_permiso(*a, **k):
        raise PermissionError("no eres el destinatario")

    monkeypatch.setattr(broker_routes.messages, "acusar", sin_permiso)
    async with _client() as c:
        r = await c.post(
            f"/v1/broker/messages/{uuid.uuid4()}/ack", json={"nombre": "x"}
        )
    assert r.status_code == 403


# ── Modelos estrictos ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "ruta,body",
    [
        ("/v1/broker/channels", {}),
        ("/v1/broker/channels", {"name": 5}),
        ("/v1/broker/channels", {"name": "ok", "extra": 1}),
        ("/v1/broker/join", {"canal": "p"}),
        ("/v1/broker/messages", {"canal": "p", "de": "a", "para": "b"}),
        ("/v1/broker/messages", {"canal": "p", "de": "a", "para": "b", "body": None}),
        (f"/v1/broker/messages/{uuid.uuid4()}/ack", {}),
        ("/v1/broker/messages/no-uuid/ack", {"nombre": "x"}),
        (
            "/v1/broker/messages/no-uuid/reply",
            {"canal": "p", "de": "a", "para": "b", "body": "x"},
        ),
    ],
)
async def test_validacion_pydantic_estricta(ruta, body):
    async with _client() as c:
        assert (await c.post(ruta, json=body)).status_code == 422


# ── Felices con servicio simulado ────────────────────────────────────────────


async def test_responder_pasa_id_del_path_como_in_reply_to(monkeypatch):
    visto = {}
    nuevo = uuid.uuid4()

    async def fake(pool, canal, de, para, in_reply_to, body):
        visto.update(canal=canal, de=de, para=para, in_reply_to=in_reply_to, body=body)
        return nuevo

    monkeypatch.setattr(broker_routes.messages, "responder", fake)
    mid = uuid.uuid4()
    async with _client() as c:
        r = await c.post(
            f"/v1/broker/messages/{mid}/reply",
            json={"canal": "p", "de": "b", "para": "a", "body": "listo"},
        )
    assert r.status_code == 200 and r.json() == {"id": str(nuevo)}
    assert visto == {
        "canal": "p",
        "de": "b",
        "para": "a",
        "in_reply_to": mid,
        "body": "listo",
    }


async def test_leave_devuelve_204(monkeypatch):
    async def fake(*a, **k):
        return None

    monkeypatch.setattr(broker_routes.channels, "salir", fake)
    async with _client() as c:
        r = await c.post("/v1/broker/leave", json={"canal": "p", "nombre": "a"})
    assert r.status_code == 204 and r.content == b""


# ── SSE: cabeceras y errores previos al flujo ────────────────────────────────


async def test_stream_cabeceras_sse(monkeypatch):
    async def ok(pool, canal, agente):
        return None

    async def flujo(pool, canal, agente, is_disconnected, last_event_id=None):
        assert (canal, agente, last_event_id) == ("p", "a", None)
        yield ": hb\n\n"

    monkeypatch.setattr(broker_routes.channels, "comprobar_miembro", ok)
    monkeypatch.setattr(broker_routes, "event_stream", flujo)
    async with _client() as c:
        r = await c.get("/v1/broker/stream", params={"canal": "p", "agente": "a"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["x-accel-buffering"] == "no"
    assert r.headers["cache-control"] == "no-cache"
    assert r.text == ": hb\n\n"


async def test_stream_pasa_last_event_id(monkeypatch):
    visto = {}

    async def ok(pool, canal, agente):
        return None

    async def flujo(pool, canal, agente, is_disconnected, last_event_id=None):
        visto["leid"] = last_event_id
        yield ": hb\n\n"

    monkeypatch.setattr(broker_routes.channels, "comprobar_miembro", ok)
    monkeypatch.setattr(broker_routes, "event_stream", flujo)
    leid = str(uuid.uuid4())
    async with _client(headers={"last-event-id": leid}) as c:
        await c.get("/v1/broker/stream", params={"canal": "p", "agente": "a"})
    assert visto["leid"] == leid


@pytest.mark.parametrize(
    "exc,status", [(CanalNoEncontrado("x"), 404), (ValueError("no unido"), 422)]
)
async def test_stream_errores_antes_de_abrir_flujo(monkeypatch, exc, status):
    async def falla(*a, **k):
        raise exc

    monkeypatch.setattr(broker_routes.channels, "comprobar_miembro", falla)
    async with _client() as c:
        r = await c.get("/v1/broker/stream", params={"canal": "p", "agente": "a"})
    assert r.status_code == status


async def test_stream_last_event_id_invalido_422(monkeypatch):
    async def ok(*a):
        return None

    monkeypatch.setattr(broker_routes.channels, "comprobar_miembro", ok)
    async with _client(headers={"last-event-id": "basura"}) as c:
        r = await c.get("/v1/broker/stream", params={"canal": "p", "agente": "a"})
    assert r.status_code == 422
