"""Modo escucha con un servidor SSE simulado (httpx.MockTransport)."""

import asyncio
import json

import httpx
import pytest
from escucha import (
    EscuchaError,
    ejecutar,
    esperar_mensaje,
    formatear_mensaje,
)

MSG = {
    "id": "11111111-1111-4111-8111-111111111111",
    "canal": "proy",
    "de": "ana",
    "para": "bob",
    "tipo": "mensaje",
    "en_respuesta_a": None,
    "body": "hola\nmundo",
    "created_at": "2026-12-16T10:00:00+00:00",
}


def evento(m=MSG):
    return f"id: {m['id']}\ndata: {json.dumps(m)}\n\n".encode()


def sse(*bloques: bytes, status=200):
    return httpx.Response(
        status, headers={"content-type": "text/event-stream"}, content=b"".join(bloques)
    )


class Broker:
    """Simula el broker: una respuesta (o excepción) por conexión."""

    def __init__(self, *respuestas):
        self.respuestas = list(respuestas)
        self.peticiones = []

    def __call__(self, request: httpx.Request):
        self.peticiones.append(request)
        r = self.respuestas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def cliente(self):
        return httpx.AsyncClient(
            transport=httpx.MockTransport(self), base_url="http://broker"
        )


class Reloj:
    def __init__(self):
        self.esperas = []

    async def sleep(self, s):
        self.esperas.append(s)


async def _esperar(broker, reloj=None):
    reloj = reloj or Reloj()
    return await esperar_mensaje(
        broker.cliente(), "proy", "bob", 2.0, 90.0, sleep=reloj.sleep
    )


# ── formato ──────────────────────────────────────────────────────────────────


def test_formato_incluye_los_campos_y_el_recordatorio():
    t = formatear_mensaje("proy", "bob", MSG)
    assert t.startswith("[enjambre] Nuevo mensaje en 'proy' para 'bob':")
    assert "de: ana" in t and "tipo: mensaje" in t and f"id: {MSG['id']}" in t
    assert "en_respuesta_a: -" in t
    assert "  hola\n  mundo" in t  # cuerpo sangrado línea a línea
    assert t.rstrip().endswith("recibir el siguiente.")
    assert "RELANZA la escucha" in t


def test_formato_con_en_respuesta_a_y_otros_tipos():
    r = "22222222-2222-4222-8222-222222222222"
    t = formatear_mensaje("p", "b", {**MSG, "tipo": "acuse", "en_respuesta_a": r})
    assert "tipo: acuse" in t and f"en_respuesta_a: {r}" in t


def test_formato_tolera_campos_ausentes():
    t = formatear_mensaje("p", "b", {"body": ""})
    assert "de: ?" in t and "RELANZA" in t


# ── esperar_mensaje: lógica ──────────────────────────────────────────────────


async def test_latido_y_mensaje_devuelve_el_mensaje():
    b = Broker(sse(b": hb\n\n", b": hb\n\n", evento()))
    assert await _esperar(b) == MSG
    assert len(b.peticiones) == 1


async def test_devuelve_solo_el_primer_mensaje():
    otro = {**MSG, "id": "x", "body": "segundo"}
    b = Broker(sse(evento(), evento(otro)))
    assert (await _esperar(b))["body"] == "hola\nmundo"


async def test_la_peticion_lleva_canal_y_agente_y_sin_last_event_id_al_empezar():
    b = Broker(sse(evento()))
    await _esperar(b)
    r = b.peticiones[0]
    assert r.url.path == "/v1/broker/stream"
    assert dict(r.url.params) == {"canal": "proy", "agente": "bob"}
    assert "last-event-id" not in r.headers


async def test_caida_y_reconexion_con_last_event_id():
    reloj = Reloj()
    b = Broker(
        httpx.ConnectError("rechazada"),  # 1: no conecta
        sse(b": hb\n\n", b"id: 7\n\n"),  # 2: solo un id y el flujo se corta
        sse(evento()),  # 3: llega el mensaje
    )
    assert await _esperar(b, reloj) == MSG
    assert len(b.peticiones) == 3
    assert reloj.esperas == [2.0, 2.0]  # backoff configurado entre intentos
    assert "last-event-id" not in b.peticiones[0].headers
    assert "last-event-id" not in b.peticiones[1].headers
    assert b.peticiones[2].headers["last-event-id"] == "7"


async def test_flujo_que_termina_sin_mensaje_reconecta():
    reloj = Reloj()
    b = Broker(sse(b": hb\n\n"), sse(b": hb\n\n"), sse(evento()))
    assert await _esperar(b, reloj) == MSG
    assert len(b.peticiones) == 3 and len(reloj.esperas) == 2


@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_5xx_se_reintenta(status):
    reloj = Reloj()
    b = Broker(httpx.Response(status), sse(evento()))
    assert await _esperar(b, reloj) == MSG
    assert reloj.esperas == [2.0]


async def test_un_5xx_con_cuerpo_de_evento_no_se_entrega():
    otro = {**MSG, "body": "el bueno"}
    b = Broker(httpx.Response(503, content=evento()), sse(evento(otro)))
    assert (await _esperar(b))["body"] == "el bueno"


class _FlujoCorrupto(httpx.AsyncByteStream):
    def __init__(self, error):
        self.error = error

    async def __aiter__(self):
        yield b": hb\n\n"
        raise self.error


@pytest.mark.parametrize(
    "error",
    [
        httpx.DecodingError("Content-Encoding corrupto"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "byte inválido"),
    ],
)
async def test_flujo_ilegible_se_reintenta_en_silencio(error, capsys):
    reloj = Reloj()
    corrupto = httpx.Response(200, stream=_FlujoCorrupto(error))
    b = Broker(corrupto, sse(evento()))
    assert await _esperar(b, reloj) == MSG
    assert reloj.esperas == [2.0]
    salida = capsys.readouterr()
    assert salida.out == "" and salida.err == ""


async def test_comando_con_flujo_ilegible_no_saca_traceback(capsys):
    corrupto = httpx.Response(200, stream=_FlujoCorrupto(httpx.DecodingError("x")))
    b = Broker(corrupto, sse(evento()))
    assert await _cmd(b) == 0
    salida = capsys.readouterr()
    assert salida.out.startswith("[enjambre]") and salida.err == ""


async def test_data_vacio_no_despierta_al_agente():
    b = Broker(sse(b"id: 3\ndata:\n\n", b"data: \n\n", evento()))
    assert await _esperar(b) == MSG  # los `data:` vacíos se ignoran


async def test_timeout_de_lectura_se_reintenta():
    b = Broker(httpx.ReadTimeout("sin datos"), sse(evento()))
    assert await _esperar(b) == MSG


@pytest.mark.parametrize("status", [400, 403, 404, 422])
async def test_4xx_es_irrecuperable_con_el_detail(status):
    b = Broker(httpx.Response(status, json={"detail": "no existe el canal"}))
    with pytest.raises(EscuchaError, match=f"{status}.*no existe el canal"):
        await _esperar(b)
    assert len(b.peticiones) == 1  # sin reintentos


async def test_redireccion_es_irrecuperable():
    b = Broker(httpx.Response(307))
    with pytest.raises(EscuchaError, match="307"):
        await _esperar(b)


async def test_data_que_no_es_json_se_entrega_como_cuerpo():
    b = Broker(sse(b"data: texto plano\n\n"))
    assert await _esperar(b) == {"body": "texto plano"}


async def test_data_json_que_no_es_objeto_se_entrega_como_cuerpo():
    b = Broker(sse(b"data: [1, 2]\n\n"))
    assert await _esperar(b) == {"body": "[1, 2]"}


async def test_solo_latidos_sin_fin_no_devuelve_nada(capsys):
    async def eterno():
        yield b": hb\n\n"
        await asyncio.Event().wait()

    b = Broker(httpx.Response(200, content=eterno()))
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(_esperar(b), 0.3)
    salida = capsys.readouterr()
    assert salida.out == "" and salida.err == ""


# ── comando: stdout/stderr y códigos de salida ───────────────────────────────

ENV = {"ENJAMBRE_BROKER_URL": "http://broker"}


async def _cmd(broker, argv=("--canal", "proy", "--agente", "bob"), env=ENV):
    reloj = Reloj()
    rc = await ejecutar(list(argv), env, broker.cliente(), reloj.sleep)
    return rc


async def test_comando_imprime_solo_el_mensaje_y_sale_0(capsys):
    reloj = Reloj()
    b = Broker(
        httpx.ConnectError("x"),
        sse(b": hb\n\n"),
        httpx.Response(503),
        sse(b": hb\n\n", evento()),
    )
    rc = await ejecutar(
        ["--canal", "proy", "--agente", "bob"], ENV, b.cliente(), reloj.sleep
    )
    salida = capsys.readouterr()
    assert rc == 0
    assert salida.out == formatear_mensaje("proy", "bob", MSG) + "\n"
    assert salida.err == ""  # ni latidos ni reconexiones: silencio total


async def test_comando_usa_el_entorno_si_no_hay_argumentos(capsys):
    b = Broker(sse(evento()))
    env = {**ENV, "ENJAMBRE_CANAL": "proy", "ENJAMBRE_NOMBRE": "bob"}
    assert await _cmd(b, argv=(), env=env) == 0
    assert dict(b.peticiones[0].url.params) == {"canal": "proy", "agente": "bob"}


async def test_los_argumentos_prevalecen_sobre_el_entorno(capsys):
    b = Broker(sse(evento()))
    env = {**ENV, "ENJAMBRE_CANAL": "otro", "ENJAMBRE_NOMBRE": "otro"}
    await _cmd(b, env=env)
    assert dict(b.peticiones[0].url.params) == {"canal": "proy", "agente": "bob"}


@pytest.mark.parametrize(
    "argv,env",
    [
        ((), ENV),
        (("--canal", "proy"), ENV),
        (("--agente", "bob"), ENV),
        (("--canal", "  ", "--agente", "bob"), ENV),
    ],
)
async def test_falta_canal_o_agente_error_a_stderr_y_exit_2(capsys, argv, env):
    b = Broker()
    assert await _cmd(b, argv, env) == 2
    salida = capsys.readouterr()
    assert salida.out == "" and "--canal" in salida.err
    assert b.peticiones == []


async def test_configuracion_invalida_exit_2_sin_stdout(capsys):
    b = Broker()
    assert await _cmd(b, env={"ENJAMBRE_BROKER_URL": "ftp://x"}) == 2
    salida = capsys.readouterr()
    assert salida.out == "" and "ENJAMBRE_BROKER_URL" in salida.err


@pytest.mark.parametrize("status", [403, 404])
async def test_rechazo_del_broker_va_a_stderr_con_exit_1(capsys, status):
    b = Broker(httpx.Response(status, json={"detail": "motivo"}))
    assert await _cmd(b) == 1
    salida = capsys.readouterr()
    assert salida.out == ""  # stdout reservado para el mensaje
    assert str(status) in salida.err and "motivo" in salida.err


async def test_argumento_desconocido_sale_por_argparse(capsys):
    with pytest.raises(SystemExit) as e:
        await _cmd(Broker(), argv=("--nada",))
    assert e.value.code == 2
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("url", ["localhost:1503", "127.0.0.1:1502", "http://:80"])
async def test_url_del_broker_mal_formada_falla_al_arrancar_sin_reintentar(capsys, url):
    b = Broker()
    assert await _cmd(b, env={"ENJAMBRE_BROKER_URL": url}) == 2
    salida = capsys.readouterr()
    assert salida.out == "" and "ENJAMBRE_BROKER_URL" in salida.err
    assert b.peticiones == []  # ni un intento: no hay bucle silencioso


async def test_host_caido_con_url_valida_sigue_reintentando():
    reloj = Reloj()
    b = Broker(httpx.ConnectError("caído"), httpx.ConnectError("caído"), sse(evento()))
    assert await _esperar(b, reloj) == MSG
    assert len(reloj.esperas) == 2
