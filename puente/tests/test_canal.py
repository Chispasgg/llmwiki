"""Modo canal: capacidad declarada, mapeo de eventos y notificaciones emitidas."""

import asyncio
import json
import re

import httpx
import pytest
from broker_client import BrokerClient
from canal import (
    CAPACIDAD_CANAL,
    EntregaCanal,
    evento_a_params,
)
from config import load_config
from mcp.shared.memory import create_client_server_memory_streams
from mcp.shared.message import SessionMessage
from mcp.types import (
    JSONRPCMessage,
    JSONRPCNotification,
    JSONRPCRequest,
    JSONRPCResponse,
)
from server import build_server, opciones_de_inicializacion

ID1 = "11111111-1111-4111-8111-111111111111"
ID2 = "22222222-2222-4222-8222-222222222222"


def msg(id_=ID1, **kw):
    base = {
        "id": id_,
        "canal": "proy",
        "de": "ana",
        "para": "bob",
        "tipo": "mensaje",
        "en_respuesta_a": None,
        "body": "hazme X",
        "created_at": "2026-12-16T10:00:00+00:00",
    }
    return {**base, **kw}


def evento(m):
    return f"id: {m['id']}\ndata: {json.dumps(m)}\n\n".encode()


# ── (a) capacidad declarada solo en modo canal ───────────────────────────────


def _srv(env, entrega=False):
    config = load_config(env)
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})),
        base_url="http://b",
    )
    ent = EntregaCanal(http, 1, 5) if entrega else None
    return build_server(config, BrokerClient("http://b", 5, http), ent), config


def test_modo_canal_declara_claude_channel():
    srv, config = _srv({"ENJAMBRE_ENTREGA": "canal"}, entrega=True)
    caps = opciones_de_inicializacion(srv, config).capabilities
    assert caps.experimental == {"claude/channel": {}}
    assert CAPACIDAD_CANAL == {"claude/channel": {}}


@pytest.mark.parametrize("env", [{}, {"ENJAMBRE_ENTREGA": "escucha"}])
def test_modo_escucha_no_declara_la_capacidad(env):
    srv, config = _srv(env)
    caps = opciones_de_inicializacion(srv, config).capabilities
    assert "claude/channel" not in (caps.experimental or {})


def test_modo_canal_exige_la_entrega():
    config = load_config({"ENJAMBRE_ENTREGA": "canal"})
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200))
    )
    with pytest.raises(ValueError, match="EntregaCanal"):
        build_server(config, BrokerClient("http://b", 5, http))


async def test_modo_canal_anade_instrucciones_y_escucha_no():
    canal, _ = _srv({"ENJAMBRE_ENTREGA": "canal"}, entrega=True)
    escucha, _ = _srv({})
    assert "<channel" in canal._mcp_server.instructions
    assert escucha._mcp_server.instructions is None


async def test_unirse_no_expone_el_contexto_como_parametro():
    srv, _ = _srv({"ENJAMBRE_ENTREGA": "canal"}, entrega=True)
    tools = {t.name: t for t in await srv.list_tools()}
    assert set(tools["unirse"].inputSchema["properties"]) == {"canal", "nombre"}
    assert len(tools) == 7


# ── (b) mapeo evento del broker -> params de la notificación ─────────────────


def test_params_content_y_meta():
    p = evento_a_params(msg())
    assert p == {
        "content": "hazme X",
        "meta": {"id": ID1, "de": "ana", "tipo": "mensaje", "canal": "proy"},
    }


def test_params_con_en_respuesta_a():
    p = evento_a_params(msg(tipo="respuesta", en_respuesta_a=ID2))
    assert p["meta"]["en_respuesta_a"] == ID2 and p["meta"]["tipo"] == "respuesta"


def test_params_claves_validas_y_valores_str():
    p = evento_a_params(msg(en_respuesta_a=ID2, created_at="x", para="y", extra=1))
    assert all(re.fullmatch(r"[A-Za-z0-9_]+", k) for k in p["meta"])
    assert all(isinstance(v, str) for v in p["meta"].values())
    assert isinstance(p["content"], str)
    assert set(p["meta"]) <= {"id", "de", "tipo", "canal", "en_respuesta_a"}


def test_params_tolera_evento_incompleto_y_rellena_el_canal():
    p = evento_a_params({"body": "solo cuerpo"}, canal="proy")
    assert p == {"content": "solo cuerpo", "meta": {"canal": "proy"}}
    assert evento_a_params({}) == {"content": "", "meta": {}}


def test_params_cuerpo_no_str_se_convierte():
    assert evento_a_params(msg(body=5))["content"] == "5"


# ── (c) EntregaCanal con SSE simulado y emisor falso ─────────────────────────


class Broker:
    def __init__(self, *respuestas):
        self.respuestas = list(respuestas)
        self.peticiones = []

    def __call__(self, request):
        self.peticiones.append(request)
        if not self.respuestas:  # tras agotar lo previsto, conexión que no entrega nada

            async def quieto():
                yield b": hb\n\n"
                await asyncio.Event().wait()

            return httpx.Response(200, content=quieto())
        r = self.respuestas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _entrega(broker):
    http = httpx.AsyncClient(transport=httpx.MockTransport(broker), base_url="http://b")

    async def sin_espera(s):
        await asyncio.sleep(0)

    return EntregaCanal(http, 0.0, 5.0, sleep=sin_espera)


def sse(*bloques, status=200):
    return httpx.Response(status, content=b"".join(bloques))


async def _esperar(cond, plazo=3.0):
    fin = asyncio.get_running_loop().time() + plazo
    while asyncio.get_running_loop().time() < fin:
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condición no cumplida")


async def test_cada_evento_produce_una_notificacion_en_orden():
    b = Broker(sse(b": hb\n\n", evento(msg(ID1)), evento(msg(ID2, body="otro"))))
    entrega, recibidos = _entrega(b), []

    async def emitir(params):
        recibidos.append(params)

    await entrega.iniciar("proy", "bob", emitir)
    await _esperar(lambda: len(recibidos) == 2)
    await entrega.detener()
    assert [p["meta"]["id"] for p in recibidos] == [ID1, ID2]
    assert recibidos[1]["content"] == "otro"
    assert dict(b.peticiones[0].url.params) == {"canal": "proy", "agente": "bob"}


async def test_deduplica_por_id_incluso_tras_reconectar():
    b = Broker(
        sse(evento(msg(ID1)), evento(msg(ID1))),  # repetido en la misma conexión
        sse(evento(msg(ID1)), evento(msg(ID2))),  # y al reconectar (al-menos-una-vez)
    )
    entrega, recibidos = _entrega(b), []

    async def emitir(params):
        recibidos.append(params)

    await entrega.iniciar("proy", "bob", emitir)
    await _esperar(lambda: len(recibidos) == 2)
    await asyncio.sleep(0.05)
    await entrega.detener()
    assert [p["meta"]["id"] for p in recibidos] == [ID1, ID2]


async def test_detener_cancela_la_tarea_y_cierra_el_flujo():
    entrega = _entrega(Broker())

    async def emitir(params):
        pass

    await entrega.iniciar("proy", "bob", emitir)
    assert entrega.activa
    await entrega.detener()
    assert not entrega.activa
    await entrega.detener()  # idempotente


async def test_iniciar_de_nuevo_sustituye_a_la_tarea_anterior():
    entrega = _entrega(Broker())

    async def emitir(params):
        pass

    await entrega.iniciar("proy", "bob", emitir)
    primera = entrega._tarea
    await entrega.iniciar("otro", "bob", emitir)
    assert primera.done() and entrega.activa
    await entrega.detener()


async def test_rechazo_irrecuperable_detiene_la_tarea_y_se_registra(caplog):
    b = Broker(httpx.Response(403, json={"detail": "solo LAN"}))
    entrega = _entrega(b)

    async def emitir(params):
        raise AssertionError("no debe emitir")

    with caplog.at_level("ERROR", logger="enjambre.canal"):
        await entrega.iniciar("proy", "bob", emitir)
        await _esperar(lambda: not entrega.activa)
    assert "403" in caplog.text and "solo LAN" in caplog.text


async def test_fallo_al_emitir_detiene_la_tarea_sin_propagar(caplog):
    b = Broker(sse(evento(msg(ID1))))
    entrega = _entrega(b)

    async def emitir(params):
        raise RuntimeError("sesión cerrada")

    with caplog.at_level("ERROR", logger="enjambre.canal"):
        await entrega.iniciar("proy", "bob", emitir)
        await _esperar(lambda: not entrega.activa)
    assert "inesperado" in caplog.text


async def test_reconecta_tras_una_caida():
    b = Broker(httpx.ConnectError("caído"), sse(evento(msg(ID1))))
    entrega, recibidos = _entrega(b), []

    async def emitir(params):
        recibidos.append(params)

    await entrega.iniciar("proy", "bob", emitir)
    await _esperar(lambda: recibidos)
    await entrega.detener()
    assert len(b.peticiones) >= 2


# ── (d) protocolo real: initialize + unirse + notificaciones por stdio simulado ──


async def _recibir(lectura, plazo=5.0):
    sm = await asyncio.wait_for(lectura.receive(), plazo)
    assert not isinstance(sm, Exception), sm
    return sm.message.root


async def _enviar(escritura, root):
    await escritura.send(SessionMessage(JSONRPCMessage(root)))


async def test_protocolo_completo_initialize_unirse_y_notificaciones():
    broker_http = Broker(
        sse(
            b": hb\n\n",
            evento(msg(ID1)),
            evento(msg(ID1)),
            evento(msg(ID2, tipo="acuse", en_respuesta_a=ID1, body="leído")),
        )
    )

    def handler(request: httpx.Request):
        if request.url.path.endswith("/join"):
            return httpx.Response(200, json={"nombre_asignado": "bob"})
        if request.url.path.endswith("/leave"):
            return httpx.Response(204)
        return broker_http(request)

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://b"
    )

    async def sin_espera(s):
        await asyncio.sleep(3600)  # tras el flujo previsto no se reconecta en el test

    config = load_config({"ENJAMBRE_ENTREGA": "canal", "ENJAMBRE_NOMBRE": "bob"})
    entrega = EntregaCanal(http, 0.0, 5.0, sleep=sin_espera)
    srv = build_server(config, BrokerClient("http://b", 5, http), entrega)

    async with create_client_server_memory_streams() as (
        (cliente_lee, cliente_escribe),
        (servidor_lee, servidor_escribe),
    ):
        tarea = asyncio.create_task(
            srv._mcp_server.run(
                servidor_lee, servidor_escribe, opciones_de_inicializacion(srv, config)
            )
        )
        try:
            await _enviar(
                cliente_escribe,
                JSONRPCRequest(
                    jsonrpc="2.0",
                    id=1,
                    method="initialize",
                    params={
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "test", "version": "0"},
                    },
                ),
            )
            init = await _recibir(cliente_lee)
            assert isinstance(init, JSONRPCResponse)
            assert init.result["capabilities"]["experimental"] == {"claude/channel": {}}

            await _enviar(
                cliente_escribe,
                JSONRPCNotification(jsonrpc="2.0", method="notifications/initialized"),
            )
            await _enviar(
                cliente_escribe,
                JSONRPCRequest(
                    jsonrpc="2.0",
                    id=2,
                    method="tools/call",
                    params={"name": "unirse", "arguments": {"canal": "proy"}},
                ),
            )
            respuestas, notificaciones = [], []
            while len(notificaciones) < 2 or not respuestas:
                m = await _recibir(cliente_lee)
                if (
                    isinstance(m, JSONRPCNotification)
                    and m.method == "notifications/claude/channel"
                ):
                    notificaciones.append(m.params)
                elif isinstance(m, JSONRPCResponse):
                    respuestas.append(m)
            assert notificaciones[0] == {
                "content": "hazme X",
                "meta": {"id": ID1, "de": "ana", "tipo": "mensaje", "canal": "proy"},
            }
            assert notificaciones[1] == {
                "content": "leído",
                "meta": {
                    "id": ID2,
                    "de": "ana",
                    "tipo": "acuse",
                    "canal": "proy",
                    "en_respuesta_a": ID1,
                },
            }
            # El id repetido (ID1) no produjo una tercera notificación.
            with pytest.raises(asyncio.TimeoutError):
                while True:
                    m = await _recibir(cliente_lee, plazo=0.3)
                    assert not (
                        isinstance(m, JSONRPCNotification)
                        and m.method == "notifications/claude/channel"
                    )
            assert entrega.activa

            # `salir` detiene la tarea de fondo.
            await _enviar(
                cliente_escribe,
                JSONRPCRequest(
                    jsonrpc="2.0",
                    id=3,
                    method="tools/call",
                    params={"name": "salir", "arguments": {}},
                ),
            )
            while True:
                m = await _recibir(cliente_lee)
                if isinstance(m, JSONRPCResponse) and m.id == 3:
                    break
            assert not entrega.activa
        finally:
            await entrega.detener()
            tarea.cancel()
            await asyncio.gather(tarea, return_exceptions=True)


async def test_en_modo_escucha_unirse_funciona_sin_entrega():
    # Camino de siempre: sin EntregaCanal ni sesión, `unirse` solo llama al broker.
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"nombre_asignado": "bob"})
        ),
        base_url="http://b",
    )
    srv = build_server(
        load_config({"ENJAMBRE_NOMBRE": "bob"}), BrokerClient("http://b", 5, http)
    )
    contenido = await srv.call_tool("unirse", {"canal": "proy"})
    assert json.loads(contenido[0].text) == {"canal": "proy", "nombre_asignado": "bob"}


# ── Robustez de la tarea de larga duración ───────────────────────────────────


class EntregaFalsa:
    """Doble de EntregaCanal: registra las llamadas y permite simular que murió."""

    def __init__(self):
        self.activa = False
        self.llamadas = []

    async def iniciar(self, canal, agente, emitir):
        self.llamadas.append((canal, agente))
        self.activa = True

    async def detener(self):
        self.activa = False


def _servidor_canal(entrega):
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"nombre_asignado": "bob"})
        ),
        base_url="http://b",
    )
    config = load_config({"ENJAMBRE_ENTREGA": "canal", "ENJAMBRE_NOMBRE": "bob"})
    return build_server(config, BrokerClient("http://b", 5, http), entrega)


async def _unirse(srv):
    contenido = await srv.call_tool("unirse", {"canal": "proy"})
    return json.loads(contenido[0].text)


async def test_reunirse_con_la_tarea_viva_no_la_reinicia():
    entrega = EntregaFalsa()
    srv = _servidor_canal(entrega)
    await _unirse(srv)
    assert await _unirse(srv) == {"canal": "proy", "nombre_asignado": "bob"}
    assert entrega.llamadas == [("proy", "bob")]


async def test_reunirse_con_la_tarea_muerta_la_reinicia_con_la_misma_identidad():
    entrega = EntregaFalsa()
    srv = _servidor_canal(entrega)
    await _unirse(srv)
    entrega.activa = False  # murió: canal borrado en el broker, fallo al emitir...
    r = await _unirse(srv)
    assert r == {"canal": "proy", "nombre_asignado": "bob"}  # misma identidad
    assert entrega.llamadas == [("proy", "bob"), ("proy", "bob")]
    assert entrega.activa


async def test_reunirse_con_tarea_muerta_real_se_reanuda_la_entrega():
    # Con la EntregaCanal de verdad: 403 -> la tarea muere; re-unirse la relanza.
    b = Broker(httpx.Response(403, json={"detail": "x"}), sse(evento(msg(ID1))))
    entrega = _entrega(b)
    srv = _servidor_canal(entrega)
    await _unirse(srv)
    await _esperar(lambda: not entrega.activa)
    await _unirse(srv)
    await _esperar(lambda: len(b.peticiones) >= 2)
    await entrega.detener()


async def test_ventana_de_ids_acotada_olvida_solo_los_mas_antiguos():
    ids = [f"id-{i}" for i in range(1, 6)]
    # ventana 3: tras 1..5 solo recuerda 3,4,5; 5 repetido se suprime, 1 vuelve a pasar.
    secuencia = [*ids, "id-5", "id-1"]
    b = Broker(sse(*[evento(msg(i)) for i in secuencia]))
    http = httpx.AsyncClient(transport=httpx.MockTransport(b), base_url="http://b")
    entrega = EntregaCanal(http, 0.0, 5.0, ventana_ids=3)
    recibidos = []

    async def emitir(params):
        recibidos.append(params["meta"]["id"])

    await entrega.iniciar("proy", "bob", emitir)
    await _esperar(lambda: len(recibidos) == 6)
    await asyncio.sleep(0.05)
    await entrega.detener()
    assert recibidos == [*ids, "id-1"]


def test_recientes_no_crece_sin_limite():
    from canal import _Recientes

    r = _Recientes(4)
    for i in range(1000):
        assert r.ya_visto(f"id-{i}") is False
        assert len(r) <= 4 and len(r._orden) <= 4
    assert r.ya_visto("id-999") and r.ya_visto("id-996")  # los 4 últimos
    assert r.ya_visto("id-995") is False  # fuera de la ventana


async def test_detener_propaga_la_cancelacion_externa():
    entrega = _entrega(Broker())

    async def terco():
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            await asyncio.sleep(0.2)  # tarda en morir: `detener` queda esperando
            raise

    entrega._tarea = asyncio.create_task(terco())
    await asyncio.sleep(0)
    esperando = asyncio.create_task(entrega.detener())
    await asyncio.sleep(0.05)
    esperando.cancel()  # cancelan a quien llama a `detener` (salir/unirse)
    with pytest.raises(asyncio.CancelledError):
        await esperando
    assert not entrega.activa


async def test_detener_normal_no_propaga_la_cancelacion_de_la_tarea_interna():
    entrega = _entrega(Broker())

    async def emitir(params):
        pass

    await entrega.iniciar("proy", "bob", emitir)
    await entrega.detener()  # la tarea acaba cancelada y eso NO se propaga
    assert not entrega.activa
