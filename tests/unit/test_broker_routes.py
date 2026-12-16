"""Tests de api/routes/broker.py sin BD: servicios simulados, app mínima."""

import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI
from routes import broker as broker_routes
from services.broker.channels import CanalNoEncontrado
from services.broker.messages import MensajeNoEncontrado

LAN = ("127.0.0.1", 50000)


class FakeBrokerPool:
    """Pool de escuchas simulado: `acquire(timeout)` + contadores de tamaño."""

    def __init__(self, size=1, idle=1, max_size=20, timeout=False):
        self._size, self._idle, self._max, self._timeout = size, idle, max_size, timeout
        self.acquire_timeouts = []

    def get_size(self):
        return self._size

    def get_idle_size(self):
        return self._idle

    def get_max_size(self):
        return self._max

    def acquire(self, timeout=None):
        self.acquire_timeouts.append(timeout)
        pool = self

        class _Ctx:
            async def __aenter__(self):
                if pool._timeout:
                    raise TimeoutError
                # Con la conexión del chequeo en uso: idle baja en 1.
                pool._idle -= 1

            async def __aexit__(self, *a):
                pool._idle += 1

        return _Ctx()


PRINCIPAL = object()


def _client(peer=LAN, headers=None, broker_pool=None):
    app = FastAPI()
    app.include_router(broker_routes.router)
    app.state.pool = PRINCIPAL
    app.state.broker_pool = broker_pool or FakeBrokerPool()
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


PROXY = "172.18.0.2"


@pytest.fixture
def proxy_de_confianza(monkeypatch):
    monkeypatch.setattr(broker_routes.settings, "BROKER_TRUSTED_PROXIES", [PROXY])


async def _status(peer, headers=None):
    async with _client(peer, headers) as c:
        return (await c.get("/v1/broker/channels")).status_code


async def test_peer_no_confiable_ignora_cabeceras_falsificadas(lista_vacia):
    # Sin proxies de confianza (por defecto) decide solo el peer directo.
    falsas = [
        {"x-forwarded-for": "10.0.0.5"},
        {"x-real-ip": "10.0.0.5"},
        [("x-forwarded-for", "10.0.0.5"), ("x-forwarded-for", "192.168.1.1")],
    ]
    for h in falsas:
        assert await _status(("8.8.8.8", 1), h) == 403, h
    # Y al revés: cabeceras públicas no bloquean a un peer LAN que no es proxy.
    assert await _status(("192.168.1.9", 1), {"x-forwarded-for": "8.8.8.8"}) == 200


async def test_peer_no_confiable_distinto_del_proxy_configurado(
    lista_vacia, proxy_de_confianza
):
    # Hay un proxy de confianza, pero este peer no es él: XFF se ignora.
    assert await _status(("192.168.1.9", 1), {"x-forwarded-for": "8.8.8.8"}) == 200
    assert await _status(("8.8.8.8", 1), {"x-forwarded-for": "192.168.1.9"}) == 403


async def test_proxy_de_confianza_cliente_lan_pasa(lista_vacia, proxy_de_confianza):
    assert await _status((PROXY, 1), {"x-forwarded-for": "192.168.1.9"}) == 200


async def test_proxy_de_confianza_cliente_publico_403(lista_vacia, proxy_de_confianza):
    assert await _status((PROXY, 1), {"x-forwarded-for": "8.8.8.8"}) == 403


async def test_proxy_de_confianza_sin_xff_403(lista_vacia, proxy_de_confianza):
    assert await _status((PROXY, 1)) == 403
    assert await _status((PROXY, 1), {"x-real-ip": "192.168.1.9"}) == 403


async def test_proxy_de_confianza_toma_la_ip_mas_a_la_derecha_no_confiable(
    lista_vacia, monkeypatch
):
    monkeypatch.setattr(
        broker_routes.settings, "BROKER_TRUSTED_PROXIES", [PROXY, "172.19.0.0/16"]
    )
    # El cliente falsea una IP LAN a la izquierda; el proxy añadió la real (pública).
    assert (
        await _status(
            (PROXY, 1), {"x-forwarded-for": "192.168.1.9, 8.8.8.8, 172.19.0.5"}
        )
        == 403
    )
    assert (
        await _status(
            (PROXY, 1), {"x-forwarded-for": "8.8.8.8, 192.168.1.9, 172.19.0.5"}
        )
        == 200
    )


async def test_xff_multiples_instancias_se_unen(lista_vacia, proxy_de_confianza):
    # La instancia del cliente (primera) y la añadida por el proxy (última) cuentan.
    publico_al_final = [
        ("x-forwarded-for", "192.168.1.9"),
        ("x-forwarded-for", "8.8.8.8"),
    ]
    lan_al_final = [("x-forwarded-for", "8.8.8.8"), ("x-forwarded-for", "192.168.1.9")]
    assert await _status((PROXY, 1), publico_al_final) == 403
    assert await _status((PROXY, 1), lan_al_final) == 200


async def test_proxy_de_confianza_cadena_ilegible_403(lista_vacia, proxy_de_confianza):
    assert await _status((PROXY, 1), {"x-forwarded-for": "192.168.1.9, basura"}) == 403


async def test_proxy_de_confianza_configurado_como_ipv4_mapped(
    lista_vacia, monkeypatch
):
    for entrada in ("::ffff:10.0.0.0/104", "::ffff:10.0.0.5"):
        monkeypatch.setattr(broker_routes.settings, "BROKER_TRUSTED_PROXIES", [entrada])
        # Peer mapeado: se reconoce como proxy y se mira XFF (cliente público => 403).
        assert (
            await _status(("::ffff:10.0.0.5", 1), {"x-forwarded-for": "8.8.8.8"}) == 403
        ), entrada
        # Peer IPv4 normal contra red configurada en forma mapeada: también casa.
        assert await _status(("10.0.0.5", 1), {"x-forwarded-for": "8.8.8.8"}) == 403, (
            entrada
        )
        assert (
            await _status(("::ffff:10.0.0.5", 1), {"x-forwarded-for": "192.168.1.9"})
            == 200
        ), entrada


async def test_normalizar_red():
    n = broker_routes._normalizar_red
    ip_network = broker_routes.ipaddress.ip_network
    assert n(ip_network("::ffff:10.0.0.0/104")) == ip_network("10.0.0.0/8")
    assert n(ip_network("::ffff:10.0.0.5/128")) == ip_network("10.0.0.5/32")
    assert n(ip_network("10.0.0.0/8")) == ip_network("10.0.0.0/8")
    assert n(ip_network("fd00::/8")) == ip_network("fd00::/8")
    # Más amplia que el espacio mapeado: no se convierte.
    assert n(ip_network("::/80")) == ip_network("::/80")


async def test_basura_a_la_derecha_del_cliente_efectivo_403(
    lista_vacia, proxy_de_confianza
):
    # De derecha a izquierda: proxy de confianza (se salta), basura => 403
    # antes de llegar a ningún cliente.
    assert (
        await _status((PROXY, 1), {"x-forwarded-for": f"192.168.1.9, basura, {PROXY}"})
        == 403
    )
    assert (
        await _status((PROXY, 1), {"x-forwarded-for": f"192.168.1.9, {PROXY}, basura"})
        == 403
    )


async def test_basura_a_la_izquierda_del_cliente_efectivo_se_ignora(
    lista_vacia, proxy_de_confianza
):
    # El cliente efectivo (10.0.0.5) es el más a la derecha no confiable: lo de su
    # izquierda son afirmaciones del cliente y no se mira.
    assert await _status((PROXY, 1), {"x-forwarded-for": "basura, 10.0.0.5"}) == 200
    assert (
        await _status((PROXY, 1), {"x-forwarded-for": f"basura, 10.0.0.5, {PROXY}"})
        == 200
    )
    # Y un cliente público no se salva por tener basura a su izquierda.
    assert (
        await _status((PROXY, 1), {"x-forwarded-for": "10.0.0.5, basura, 8.8.8.8"})
        == 403
    )


async def test_proxy_de_confianza_cidr_e_ipv6(lista_vacia, monkeypatch):
    monkeypatch.setattr(
        broker_routes.settings, "BROKER_TRUSTED_PROXIES", ["10.0.0.0/8", "fd00::/8"]
    )
    assert await _status(("10.9.9.9", 1), {"x-forwarded-for": "192.168.1.9"}) == 200
    assert await _status(("fd00::1", 1), {"x-forwarded-for": "192.168.1.9"}) == 200
    assert (
        await _status(("10.9.9.9", 1), {"x-forwarded-for": "2001:4860:4860::8888"})
        == 403
    )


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

    bp = FakeBrokerPool()

    async def flujo(pool, canal, agente, is_disconnected, last_event_id=None):
        assert pool is bp  # el SSE usa el pool dedicado, no el principal
        assert (canal, agente, last_event_id) == ("p", "a", None)
        yield ": hb\n\n"

    monkeypatch.setattr(broker_routes.channels, "comprobar_miembro", ok)
    monkeypatch.setattr(broker_routes, "event_stream", flujo)
    async with _client(broker_pool=bp) as c:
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


# ── Config BROKER_TRUSTED_PROXIES ────────────────────────────────────────────


@pytest.mark.parametrize(
    "valor,esperado",
    [
        ("", []),
        ("10.0.0.1/32", ["10.0.0.1/32"]),
        ("10.0.0.1, 172.18.0.0/16", ["10.0.0.1", "172.18.0.0/16"]),
        ('["10.0.0.0/8","172.18.0.2"]', ["10.0.0.0/8", "172.18.0.2"]),
    ],
)
def test_config_trusted_proxies_json_csv_y_vacio(monkeypatch, valor, esperado):
    from config import Settings

    monkeypatch.setenv("BROKER_TRUSTED_PROXIES", valor)
    assert Settings().BROKER_TRUSTED_PROXIES == esperado


def test_config_trusted_proxies_por_defecto_vacio(monkeypatch):
    from config import Settings

    monkeypatch.delenv("BROKER_TRUSTED_PROXIES", raising=False)
    assert Settings(_env_file=None).BROKER_TRUSTED_PROXIES == []


def test_config_trusted_proxies_invalido_falla_al_arrancar(monkeypatch):
    from config import Settings

    monkeypatch.setenv("BROKER_TRUSTED_PROXIES", "no-es-ip")
    with pytest.raises(ValueError):
        Settings()


# ── Pool dedicado de escuchas ────────────────────────────────────────────────


@pytest.fixture
def stream_ok(monkeypatch):
    visto = {"precomprobacion": None, "stream": None}

    async def comprobar(pool, canal, agente):
        visto["precomprobacion"] = pool

    async def flujo(pool, canal, agente, is_disconnected, last_event_id=None):
        visto["stream"] = pool
        yield ": hb\n\n"

    monkeypatch.setattr(broker_routes.channels, "comprobar_miembro", comprobar)
    monkeypatch.setattr(broker_routes, "event_stream", flujo)
    return visto


async def _stream(bp):
    async with _client(broker_pool=bp) as c:
        return await c.get("/v1/broker/stream", params={"canal": "p", "agente": "a"})


async def test_stream_usa_pool_dedicado_y_precomprueba_con_el_principal(stream_ok):
    bp = FakeBrokerPool(size=3, idle=2, max_size=20)
    r = await _stream(bp)
    assert r.status_code == 200
    assert stream_ok["stream"] is bp and stream_ok["precomprobacion"] is PRINCIPAL
    assert bp.acquire_timeouts == [broker_routes.settings.BROKER_STREAM_ACQUIRE_TIMEOUT]


async def test_stream_503_si_expira_la_espera_de_conexion(stream_ok):
    r = await _stream(FakeBrokerPool(timeout=True))
    assert r.status_code == 503 and "escuchas" in r.json()["detail"]
    assert stream_ok["stream"] is None


async def test_stream_503_si_no_queda_holgura_para_las_consultas_de_la_escucha(
    stream_ok,
):
    # 20 de 20 en uso con la nuestra: concederla dejaría a las escuchas sin conexión
    # libre para consultar.
    r = await _stream(FakeBrokerPool(size=20, idle=1, max_size=20))
    assert r.status_code == 503 and stream_ok["stream"] is None
    # Una menos en uso: hay holgura.
    assert (
        await _stream(FakeBrokerPool(size=20, idle=2, max_size=20))
    ).status_code == 200


async def test_endpoints_cortos_usan_el_pool_principal(monkeypatch):
    vistos = []

    async def fake(pool):
        vistos.append(pool)
        return []

    monkeypatch.setattr(broker_routes.channels, "listar_canales", fake)
    bp = FakeBrokerPool(timeout=True)  # pool de escuchas "lleno"
    async with _client(broker_pool=bp) as c:
        assert (await c.get("/v1/broker/channels")).status_code == 200
    assert vistos == [PRINCIPAL] and bp.acquire_timeouts == []


_VARS_POOL = (
    "BROKER_POOL_MIN_SIZE",
    "BROKER_POOL_MAX_SIZE",
    "BROKER_STREAM_ACQUIRE_TIMEOUT",
    "BROKER_POOL_CLOSE_TIMEOUT",
)


def _settings(monkeypatch, env):
    """Settings puro: sin .env y sin variables BROKER_POOL_*/BROKER_STREAM_* heredadas."""
    from config import Settings

    for v in _VARS_POOL:
        monkeypatch.delenv(v, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


def test_config_pool_broker_valores_por_defecto(monkeypatch):
    st = _settings(monkeypatch, {})
    assert (st.BROKER_POOL_MIN_SIZE, st.BROKER_POOL_MAX_SIZE) == (1, 20)
    assert st.BROKER_STREAM_ACQUIRE_TIMEOUT == 2.0
    assert st.BROKER_POOL_CLOSE_TIMEOUT == 5.0


@pytest.mark.parametrize(
    "env,ok",
    [
        ({"BROKER_POOL_MAX_SIZE": "2", "BROKER_POOL_MIN_SIZE": "2"}, True),
        ({"BROKER_STREAM_ACQUIRE_TIMEOUT": "0.5"}, True),
        ({"BROKER_POOL_CLOSE_TIMEOUT": "0.5"}, True),
        ({"BROKER_POOL_MAX_SIZE": "1", "BROKER_POOL_MIN_SIZE": "0"}, False),
        ({"BROKER_POOL_MAX_SIZE": "5", "BROKER_POOL_MIN_SIZE": "6"}, False),
        ({"BROKER_POOL_MIN_SIZE": "-1"}, False),
    ],
)
def test_config_pool_broker_validada(monkeypatch, env, ok):
    if ok:
        _settings(monkeypatch, env)
    else:
        with pytest.raises(ValueError):
            _settings(monkeypatch, env)


@pytest.mark.parametrize("valor", ["0", "-1", "inf", "nan"])
@pytest.mark.parametrize(
    "campo", ["BROKER_STREAM_ACQUIRE_TIMEOUT", "BROKER_POOL_CLOSE_TIMEOUT"]
)
def test_config_timeouts_invalidos_fallan_nombrando_el_campo(monkeypatch, campo, valor):
    with pytest.raises(ValueError, match=campo):
        _settings(monkeypatch, {campo: valor})


async def test_stream_rechaza_por_capacidad_antes_de_tocar_el_pool_principal(
    monkeypatch,
):
    llamadas = []

    async def comprobar(pool, canal, agente):
        llamadas.append(pool)

    async def flujo(pool, canal, agente, is_disconnected, last_event_id=None):
        yield ": hb\n\n"

    monkeypatch.setattr(broker_routes.channels, "comprobar_miembro", comprobar)
    monkeypatch.setattr(broker_routes, "event_stream", flujo)
    r = await _stream(FakeBrokerPool(timeout=True))
    assert r.status_code == 503
    assert llamadas == []  # el pool principal no se usó
    # Con capacidad, sí se precomprueba (y 404/422 siguen mapeándose).
    r = await _stream(FakeBrokerPool(size=3, idle=2))
    assert llamadas == [PRINCIPAL]


# ── Cierre acotado de pools (startup/hosted.py) ──────────────────────────────


class _PoolCierre:
    def __init__(self, cuelga):
        self.cuelga, self.cerrado, self.terminado = cuelga, False, False

    async def close(self):
        if self.cuelga:
            await asyncio.sleep(60)  # escucha SSE viva que no devuelve su conexión
        self.cerrado = True

    def terminate(self):
        self.terminado = True


async def test_cierre_acotado_cierra_normalmente():
    from startup.hosted import cerrar_pool_con_limite

    p = _PoolCierre(cuelga=False)
    await cerrar_pool_con_limite(p, 1.0)
    assert p.cerrado and not p.terminado


async def test_cierre_acotado_termina_a_la_fuerza_si_close_cuelga():
    from startup.hosted import cerrar_pool_con_limite

    p = _PoolCierre(cuelga=True)
    await asyncio.wait_for(cerrar_pool_con_limite(p, 0.1), 5)
    assert p.terminado and not p.cerrado
