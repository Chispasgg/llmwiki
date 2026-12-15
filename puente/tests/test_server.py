"""Herramientas MCP del puente con el broker simulado (httpx.MockTransport)."""

import asyncio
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
        self.fallar = False
        self.fallar_leave = False

    def __call__(self, request: httpx.Request):
        cuerpo = json.loads(request.content) if request.content else None
        self.peticiones.append((request.method, request.url.path, cuerpo))
        ruta = request.url.path
        if ruta.endswith("/join") and self.fallar:
            return httpx.Response(409, json={"detail": "conflicto"})
        if ruta.endswith("/join"):
            return httpx.Response(200, json={"nombre_asignado": self.asignado})
        if ruta.endswith("/leave") and self.fallar_leave:
            return httpx.Response(409, json={"detail": "conflicto"})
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


async def test_enviar_y_responder_con_canal_igual_al_de_la_sesion_ok():
    srv, falso = _servidor()
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    await _llamar(srv, "enviar", {"para": "bob", "body": "x", "canal": "proy"})
    await _llamar(
        srv,
        "responder",
        {"message_id": ID, "para": "bob", "body": "x", "canal": " proy "},
    )
    assert [p[2]["canal"] for p in falso.peticiones[-2:]] == ["proy", "proy"]


@pytest.mark.parametrize("herramienta", ["enviar", "responder"])
async def test_canal_distinto_al_de_la_sesion_es_error_y_no_llama_al_broker(
    herramienta,
):
    srv, falso = _servidor()
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    llamadas = len(falso.peticiones)
    args = {"para": "bob", "body": "x", "canal": "otro"}
    if herramienta == "responder":
        args["message_id"] = ID
    with pytest.raises(Exception, match="proy.*otro|otro"):
        await _llamar(srv, herramienta, args)
    assert len(falso.peticiones) == llamadas


# ── Una sola membresía ───────────────────────────────────────────────────────


async def test_unirse_a_otro_canal_estando_unido_es_error_y_conserva_la_sesion():
    srv, falso = _servidor()
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    llamadas = len(falso.peticiones)
    with pytest.raises(Exception, match="salir"):
        await _llamar(srv, "unirse", {"canal": "otro", "nombre": "ana"})
    assert len(falso.peticiones) == llamadas  # no llegó al broker
    await _llamar(srv, "enviar", {"para": "bob", "body": "x"})
    assert falso.peticiones[-1][2]["canal"] == "proy"  # la sesión sigue intacta


async def test_volver_a_unirse_al_mismo_canal_no_cambia_el_nombre_ni_llama_al_broker():
    srv, falso = _servidor(asignado="ana")
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    falso.asignado = "ana-2"  # si se llamara de nuevo, el broker te vería presente
    r = await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    assert r == {"canal": "proy", "nombre_asignado": "ana"}
    r = await _llamar(srv, "unirse", {"canal": " proy "})  # sin nombre ni espacios
    assert r == {"canal": "proy", "nombre_asignado": "ana"}
    assert len([p for p in falso.peticiones if p[1].endswith("/join")]) == 1
    await _llamar(srv, "enviar", {"para": "bob", "body": "x"})
    assert falso.peticiones[-1][2]["de"] == "ana"


async def test_tras_salir_se_puede_unir_a_otro_canal():
    srv, falso = _servidor()
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    await _llamar(srv, "salir")
    r = await _llamar(srv, "unirse", {"canal": "otro", "nombre": "ana"})
    assert r["canal"] == "otro"


async def test_salir_rechazado_por_el_broker_conserva_la_membresia():
    srv, falso = _servidor()
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    falso.fallar_leave = True
    with pytest.raises(Exception, match="Broker 409"):
        await _llamar(srv, "salir")
    falso.fallar_leave = False
    await _llamar(srv, "enviar", {"para": "bob", "body": "x"})
    assert falso.peticiones[-1][2]["de"] == "ana"


# ── Serialización de unirse/salir ────────────────────────────────────────────


async def test_unirse_concurrentes_no_se_pisan():
    llamadas = []

    async def lento(request: httpx.Request):
        llamadas.append(json.loads(request.content)["canal"])
        await asyncio.sleep(0.05)  # ventana en la que la 2ª pasaría las comprobaciones
        return httpx.Response(200, json={"nombre_asignado": "ana"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(lento), base_url="http://b")
    srv = build_server(
        load_config({"ENJAMBRE_NOMBRE": "ana"}), BrokerClient("http://b", 5, http)
    )
    resultados = await asyncio.gather(
        _llamar(srv, "unirse", {"canal": "uno"}),
        _llamar(srv, "unirse", {"canal": "otro"}),
        return_exceptions=True,
    )
    exitos = [r for r in resultados if isinstance(r, dict)]
    errores = [r for r in resultados if isinstance(r, Exception)]
    assert len(exitos) == 1 and len(errores) == 1 and "salir" in str(errores[0])
    assert llamadas == ["uno"]  # el broker solo vio una unión


# ── ENJAMBRE_CANAL solo es el valor por defecto de `unirse` ──────────────────


async def test_unirse_sin_canal_usa_enjambre_canal():
    srv, falso = _servidor({"ENJAMBRE_CANAL": "por-defecto", "ENJAMBRE_NOMBRE": "ana"})
    r = await _llamar(srv, "unirse")
    assert r["canal"] == "por-defecto"
    assert falso.peticiones[0][2]["canal"] == "por-defecto"


async def test_unirse_sin_canal_ni_enjambre_canal_es_error():
    srv, falso = _servidor({"ENJAMBRE_NOMBRE": "ana"})
    with pytest.raises(Exception, match="ENJAMBRE_CANAL"):
        await _llamar(srv, "unirse")
    assert falso.peticiones == []


async def test_enjambre_canal_no_vale_como_canal_de_envio_sin_unirse():
    srv, falso = _servidor({"ENJAMBRE_CANAL": "por-defecto", "ENJAMBRE_NOMBRE": "ana"})
    with pytest.raises(Exception, match="unirse"):
        await _llamar(srv, "enviar", {"para": "bob", "body": "x"})
    assert falso.peticiones == []


# ── Nombre de solo espacios ──────────────────────────────────────────────────


@pytest.mark.parametrize("nombre", ["   ", "\t\n", ""])
async def test_nombre_de_solo_espacios_usa_el_entorno(nombre):
    srv, falso = _servidor({"ENJAMBRE_NOMBRE": "del-entorno"})
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": nombre})
    assert falso.peticiones[0][2]["nombre"] == "del-entorno"


async def test_nombre_de_solo_espacios_sin_entorno_es_error():
    srv, falso = _servidor()
    with pytest.raises(Exception, match="ENJAMBRE_NOMBRE"):
        await _llamar(srv, "unirse", {"canal": "proy", "nombre": "   "})
    assert falso.peticiones == []


async def test_el_nombre_con_espacios_alrededor_se_normaliza():
    srv, falso = _servidor()
    await _llamar(srv, "unirse", {"canal": " proy ", "nombre": "  ana  "})
    assert falso.peticiones[0][2] == {"canal": "proy", "nombre": "ana"}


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


@pytest.mark.parametrize(
    "herramienta,args",
    [
        ("enviar", {"para": "bob", "body": "x"}),
        ("acusar", {"message_id": ID}),
        ("responder", {"message_id": ID, "para": "ana", "body": "x"}),
        ("salir", {}),
    ],
)
async def test_sin_unirse_primero_error_claro(herramienta, args):
    srv, falso = _servidor()
    with pytest.raises(Exception, match="unirse"):
        await _llamar(srv, herramienta, args)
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


@pytest.mark.parametrize("herramienta", ["enviar", "responder"])
@pytest.mark.parametrize("canal", ["", "   ", "\t"])
async def test_canal_en_blanco_usa_el_de_la_sesion(herramienta, canal):
    srv, falso = _servidor()
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    args = {"para": "bob", "body": "x", "canal": canal}
    if herramienta == "responder":
        args["message_id"] = ID
    await _llamar(srv, herramienta, args)
    assert falso.peticiones[-1][2]["canal"] == "proy"


async def test_salir_concurrentes_no_se_pisan():
    salidas = []

    async def lento(request: httpx.Request):
        if request.url.path.endswith("/join"):
            return httpx.Response(200, json={"nombre_asignado": "ana"})
        salidas.append(1)
        await asyncio.sleep(0.05)
        return httpx.Response(204)

    http = httpx.AsyncClient(transport=httpx.MockTransport(lento), base_url="http://b")
    srv = build_server(load_config({}), BrokerClient("http://b", 5, http))
    await _llamar(srv, "unirse", {"canal": "proy", "nombre": "ana"})
    resultados = await asyncio.gather(
        _llamar(srv, "salir"), _llamar(srv, "salir"), return_exceptions=True
    )
    assert len([r for r in resultados if isinstance(r, dict)]) == 1
    assert len([r for r in resultados if isinstance(r, Exception)]) == 1
    assert len(salidas) == 1  # el broker solo vio una salida
