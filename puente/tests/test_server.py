"""Herramientas MCP del puente con el broker simulado (httpx.MockTransport)."""

import json

import httpx
import pytest
from broker_client import BrokerClient
from config import load_config
from server import build_server

ID = "11111111-1111-4111-8111-111111111111"


class BrokerFalso:
    """Registra las peticiones y responde según la ruta."""

    def __init__(self, asignado="ana"):
        self.peticiones = []
        self.asignado = asignado

    def __call__(self, request: httpx.Request):
        cuerpo = json.loads(request.content) if request.content else None
        self.peticiones.append((request.method, request.url.path, cuerpo))
        ruta = request.url.path
        if ruta.endswith("/join"):
            return httpx.Response(200, json={"nombre_asignado": self.asignado})
        if ruta.endswith("/leave"):
            return httpx.Response(204)
        if ruta.endswith("/ack"):
            return httpx.Response(
                200,
                json={
                    "acuse_id": "a1",
                    "emisor_original": "ana",
                    "canal": "proy",
                    "era_mensaje": True,
                },
            )
        if ruta.endswith("/channels") and request.method == "GET":
            return httpx.Response(
                200, json=[{"id": "1", "name": "proy", "agentes": []}]
            )
        if ruta.endswith("/channels"):
            return httpx.Response(200, json={"id": "1", "name": cuerpo["name"]})
        return httpx.Response(200, json={"id": "m1"})


def _servidor(env=None, asignado="ana"):
    falso = BrokerFalso(asignado)
    http = httpx.AsyncClient(transport=httpx.MockTransport(falso), base_url="http://b")
    srv = build_server(load_config(env or {}), BrokerClient("http://b", 5, http))
    return srv, falso


async def _llamar(srv, nombre, args=None):
    contenido = await srv.call_tool(nombre, args or {})
    if isinstance(contenido, tuple):  # (contenido, salida estructurada)
        contenido = contenido[0]
    partes = [json.loads(c.text) for c in contenido]
    return partes[0] if len(partes) == 1 else partes


async def test_expone_las_siete_herramientas():
    srv, _ = _servidor()
    nombres = {t.name for t in await srv.list_tools()}
    assert nombres == {
        "listar_canales",
        "crear_canal",
        "unirse",
        "salir",
        "enviar",
        "acusar",
        "responder",
    }
    assert all(t.description for t in await srv.list_tools())


# ── Resolución del nombre: parámetro > entorno > error ───────────────────────


async def test_unirse_prefiere_el_parametro_al_entorno():
    srv, falso = _servidor({"ENJAMBRE_NOMBRE": "del-entorno"})
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "del-parametro"})
    assert falso.peticiones[0][2] == {"canal": "proy", "nombre": "del-parametro"}


async def test_unirse_usa_el_entorno_si_no_hay_parametro():
    srv, falso = _servidor({"ENJAMBRE_NOMBRE": "del-entorno"})
    await _llamar(srv, "unirse", {"canal": "proy"})
    assert falso.peticiones[0][2]["nombre"] == "del-entorno"


async def test_unirse_sin_nombre_es_un_error_claro_y_no_llama_al_broker():
    srv, falso = _servidor()
    with pytest.raises(Exception, match="ENJAMBRE_NOMBRE"):
        await _llamar(srv, "unirse", {"canal": "proy"})
    assert falso.peticiones == []


async def test_unirse_devuelve_y_guarda_el_nombre_asignado_con_sufijo():
    srv, falso = _servidor(asignado="ana-2")
    r = await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    assert r == {"canal": "proy", "nombre_asignado": "ana-2"}
    await _llamar(srv, "enviar", {"para": "bob", "body": "hola"})
    assert falso.peticiones[-1][2]["de"] == "ana-2"  # no «ana»


# ── enviar / acusar / responder usan el estado guardado ──────────────────────


async def test_enviar_usa_mi_nombre_y_el_canal_guardados():
    srv, falso = _servidor()
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    r = await _llamar(srv, "enviar", {"para": "bob", "body": "hola"})
    assert r == {"id": "m1"}
    assert falso.peticiones[-1] == (
        "POST",
        "/v1/broker/messages",
        {"canal": "proy", "de": "ana", "para": "bob", "body": "hola"},
    )


async def test_enviar_con_canal_explicito_lo_prefiere():
    srv, falso = _servidor()
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    await _llamar(srv, "enviar", {"para": "bob", "body": "x", "canal": "otro"})
    assert falso.peticiones[-1][2]["canal"] == "otro"


async def test_acusar_usa_mi_nombre_y_devuelve_los_datos_del_emisor():
    srv, falso = _servidor(asignado="bob")
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "bob"})
    r = await _llamar(srv, "acusar", {"message_id": ID})
    assert r["emisor_original"] == "ana" and r["canal"] == "proy"
    assert falso.peticiones[-1] == (
        "POST",
        f"/v1/broker/messages/{ID}/ack",
        {"nombre": "bob"},
    )


async def test_responder_usa_mi_nombre_y_el_id_como_in_reply_to():
    srv, falso = _servidor(asignado="bob")
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "bob"})
    r = await _llamar(
        srv, "responder", {"message_id": ID, "para": "ana", "body": "listo"}
    )
    assert r == {"id": "m1"}
    assert falso.peticiones[-1] == (
        "POST",
        f"/v1/broker/messages/{ID}/reply",
        {"canal": "proy", "de": "bob", "para": "ana", "body": "listo"},
    )


async def test_canal_por_defecto_del_entorno_si_no_hay_sesion_de_canal():
    srv, falso = _servidor({"ENJAMBRE_CANAL": "por-defecto"})
    await _llamar(srv, "unirse", {"canal": "por-defecto", "nombre": "ana"})
    await _llamar(srv, "salir")
    # tras salir se limpia la sesión; sin canal ni sesión usa ENJAMBRE_CANAL pero falta nombre
    with pytest.raises(Exception, match="unirse"):
        await _llamar(srv, "enviar", {"para": "bob", "body": "x"})


@pytest.mark.parametrize(
    "herramienta,args",
    [
        ("enviar", {"para": "bob", "body": "x"}),
        ("acusar", {"message_id": ID}),
        ("responder", {"message_id": ID, "para": "ana", "body": "x"}),
        ("salir", {"canal": "proy"}),
    ],
)
async def test_sin_unirse_primero_error_claro(herramienta, args):
    srv, falso = _servidor()
    with pytest.raises(Exception, match="unirse"):
        await _llamar(srv, herramienta, args)
    assert falso.peticiones == []


async def test_enviar_sin_canal_alguno_error_claro():
    srv, falso = _servidor()
    with pytest.raises(Exception, match="canal"):
        await _llamar(srv, "enviar", {"para": "bob", "body": "x"})
    assert falso.peticiones == []


async def test_salir_usa_el_canal_y_nombre_guardados_y_limpia_la_sesion():
    srv, falso = _servidor()
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    r = await _llamar(srv, "salir")
    assert r == {"canal": "proy", "salido": True}
    assert falso.peticiones[-1] == (
        "POST",
        "/v1/broker/leave",
        {"canal": "proy", "nombre": "ana"},
    )
    with pytest.raises(Exception, match="unirse"):
        await _llamar(srv, "enviar", {"para": "bob", "body": "x", "canal": "proy"})


async def test_listar_y_crear_canal():
    srv, falso = _servidor()
    r = await _llamar(srv, "listar_canales")
    assert r["name"] == "proy"
    r = await _llamar(srv, "crear_canal", {"name": "nuevo"})
    assert r["name"] == "nuevo"


async def test_error_del_broker_llega_al_agente_con_el_detail():
    def rechaza(request):
        return httpx.Response(
            422, json={"detail": "El destinatario 'zoe' no está presente"}
        )

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(rechaza), base_url="http://b"
    )
    srv = build_server(
        load_config({"ENJAMBRE_NOMBRE": "ana"}), BrokerClient("http://b", 5, http)
    )
    # `unirse` falla con el detail del broker y no deja sesión a medias.
    with pytest.raises(Exception, match="no está presente"):
        await _llamar(srv, "unirse", {"canal": "proy"})
    with pytest.raises(Exception, match="unirse"):
        await _llamar(srv, "enviar", {"para": "zoe", "body": "x", "canal": "proy"})
