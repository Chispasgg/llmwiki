"""Integración de api/services/broker/stream.py contra un Postgres real.

Se omite sin BROKER_TEST_DATABASE_URL. Esquema propio (`broker_test_stream`).
Se espera por condición con plazo, no por tiempos fijos.
"""

import asyncio
import os
import time
from pathlib import Path

import asyncpg
import pytest
from services.broker import channels, messages
from services.broker import stream as stream_mod
from services.broker.channels import CanalNoEncontrado
from services.broker.stream import HEARTBEAT, event_stream

DB_URL = os.environ.get("BROKER_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DB_URL, reason="BROKER_TEST_DATABASE_URL no definida"
)

MIGRATION = (
    Path(__file__).parent.parent / "api" / "db" / "migrations" / "027_broker.sql"
)
PLAZO = 8.0


@pytest.fixture
async def pool():
    admin = await asyncpg.connect(DB_URL)
    await admin.execute(
        "DROP SCHEMA IF EXISTS broker_test_stream CASCADE; CREATE SCHEMA broker_test_stream"
    )
    await admin.close()
    p = await asyncpg.create_pool(
        DB_URL,
        min_size=2,
        max_size=15,
        server_settings={"search_path": "broker_test_stream,public"},
    )
    await p.execute(MIGRATION.read_text())
    await p.execute("UPDATE broker_settings SET heartbeat_seconds = 1")
    await channels.crear_canal(p, "proy")
    await channels.unirse(p, "proy", "ana")
    await channels.unirse(p, "proy", "bob")
    yield p
    await p.close()


async def _no_desconectado():
    return False


class Escucha:
    """Consume un event_stream en una tarea y acumula lo recibido."""

    def __init__(self, pool, agent="bob", last_event_id=None, is_disconnected=None):
        self.eventos: list[str] = []
        self.error = None
        self.gen = event_stream(
            pool, "proy", agent, is_disconnected or _no_desconectado, last_event_id
        )
        self.task = asyncio.create_task(self._run())

    async def _run(self):
        try:
            async for ev in self.gen:
                self.eventos.append(ev)
        except Exception as e:  # noqa: BLE001 - se inspecciona desde el test
            self.error = e

    def ids(self):
        return [e.split("\n")[0][4:] for e in self.eventos if e.startswith("id: ")]

    async def cerrar(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        await self.gen.aclose()


async def esperar(cond, plazo=PLAZO):
    fin = time.monotonic() + plazo
    while time.monotonic() < fin:
        if cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condición no cumplida en el plazo")


async def test_pendiente_al_conectar(pool):
    mid = await messages.enviar(pool, "proy", "ana", "bob", "hola")
    e = Escucha(pool)
    try:
        await esperar(lambda: e.ids())
        assert e.ids() == [str(mid)]
        assert '"para": "bob"' in e.eventos[0] and '"canal": "proy"' in e.eventos[0]
    finally:
        await e.cerrar()


async def test_insert_despierta_por_notify(pool, monkeypatch):
    # Latido largo: el sondeo del latido no puede entregar el mensaje dentro del plazo.
    await pool.execute("UPDATE broker_settings SET heartbeat_seconds = 60")
    lectura_inicial_hecha = asyncio.Event()
    real = stream_mod.mensajes_pendientes

    async def spy(*a, **k):
        r = await real(*a, **k)
        lectura_inicial_hecha.set()
        return r

    monkeypatch.setattr(stream_mod, "mensajes_pendientes", spy)
    e = Escucha(pool)
    try:
        # El listener se registra ANTES de la lectura inicial: un mensaje insertado
        # después de que ésta termine solo puede llegar por NOTIFY.
        await asyncio.wait_for(lectura_inicial_hecha.wait(), PLAZO)
        mid = await messages.enviar(pool, "proy", "ana", "bob", "ping")
        await esperar(lambda: str(mid) in e.ids(), plazo=5)
    finally:
        await e.cerrar()


async def test_no_recibe_mensajes_de_otros_destinatarios(pool):
    e = Escucha(pool)
    try:
        await esperar(lambda: HEARTBEAT in e.eventos)
        await messages.enviar(pool, "proy", "bob", "ana", "para ana")
        mid = await messages.enviar(pool, "proy", "ana", "bob", "para bob")
        await esperar(lambda: str(mid) in e.ids())
        assert e.ids() == [str(mid)]
    finally:
        await e.cerrar()


async def test_sin_doble_entrega_y_last_event_id(pool):
    m1 = await messages.enviar(pool, "proy", "ana", "bob", "uno")
    e = Escucha(pool)
    try:
        await esperar(lambda: e.ids())
        m2 = await messages.enviar(pool, "proy", "ana", "bob", "dos")
        await esperar(lambda: str(m2) in e.ids())
        await asyncio.sleep(0.3)  # margen para detectar un posible duplicado
        assert e.ids() == [str(m1), str(m2)]
    finally:
        await e.cerrar()
    e2 = Escucha(pool, last_event_id=str(m1))
    try:
        await esperar(lambda: e2.ids())
        assert e2.ids() == [str(m2)]
    finally:
        await e2.cerrar()


async def test_latido_sin_trafico_y_refresca_presencia(pool):
    e = Escucha(pool)
    try:
        await esperar(lambda: HEARTBEAT in e.eventos)
        await pool.execute(
            "UPDATE broker_agents SET last_listen_at = now() - interval '1 hour' WHERE name='bob'"
        )
        await esperar(lambda: len([x for x in e.eventos if x == HEARTBEAT]) >= 3)
        edad = await pool.fetchval(
            "SELECT extract(epoch FROM now() - last_listen_at) FROM broker_agents WHERE name='bob'"
        )
        assert edad < 10
    finally:
        await e.cerrar()


async def test_segunda_escucha_termina_la_primera(pool):
    e1 = Escucha(pool)
    try:
        await esperar(lambda: HEARTBEAT in e1.eventos)  # e1 ya registrada y escuchando
        e2 = Escucha(pool)
        try:
            await asyncio.wait_for(e1.task, PLAZO)  # e1 termina sola
            assert e1.error is None
            mid = await messages.enviar(pool, "proy", "ana", "bob", "solo e2")
            await esperar(lambda: str(mid) in e2.ids())
            assert not e2.task.done()
            assert str(mid) not in e1.ids()
        finally:
            await e2.cerrar()
    finally:
        await e1.cerrar()


async def test_salir_termina_la_escucha(pool):
    e = Escucha(pool)
    try:
        await esperar(lambda: HEARTBEAT in e.eventos)
        await channels.salir(pool, "proy", "bob")
        await asyncio.wait_for(e.task, PLAZO)
    finally:
        await e.cerrar()


async def test_termina_si_el_cliente_se_desconecta(pool):
    desconectado = False

    async def is_disc():
        return desconectado

    e = Escucha(pool, is_disconnected=is_disc)
    try:
        await esperar(lambda: HEARTBEAT in e.eventos)
        desconectado = True
        await asyncio.wait_for(e.task, PLAZO)
    finally:
        await e.cerrar()


async def test_errores_de_entrada(pool):
    for kwargs in (
        {"canal": "nada", "agente": "bob"},
        {"canal": "proy", "agente": "intruso"},
        {"canal": "proy", "agente": ""},
    ):
        gen = event_stream(pool, kwargs["canal"], kwargs["agente"], _no_desconectado)
        with pytest.raises(ValueError):
            await gen.__anext__()
    with pytest.raises(CanalNoEncontrado):
        await event_stream(pool, "nada", "bob", _no_desconectado).__anext__()
    with pytest.raises(ValueError):
        await event_stream(pool, "proy", "bob", _no_desconectado, "no-uuid").__anext__()


@pytest.fixture
def espia_listener(monkeypatch):
    llamadas = {"add": 0, "remove": 0}
    add, remove = asyncpg.Connection.add_listener, asyncpg.Connection.remove_listener

    async def spy_add(self, *a, **k):
        llamadas["add"] += 1
        return await add(self, *a, **k)

    async def spy_remove(self, *a, **k):
        llamadas["remove"] += 1
        return await remove(self, *a, **k)

    monkeypatch.setattr(asyncpg.Connection, "add_listener", spy_add)
    monkeypatch.setattr(asyncpg.Connection, "remove_listener", spy_remove)
    return llamadas


async def test_limpieza_al_cancelar_la_tarea_que_espera(pool, espia_listener):
    libres = pool.get_idle_size()
    e = Escucha(pool)
    await esperar(
        lambda: HEARTBEAT in e.eventos
    )  # suspendido esperando el siguiente evento
    e.task.cancel()
    await asyncio.gather(e.task, return_exceptions=True)
    assert espia_listener == {"add": 1, "remove": 1}
    await esperar(lambda: pool.get_idle_size() >= libres)  # conexión devuelta al pool


async def test_limpieza_con_aclose_suspendido_en_un_yield(pool, espia_listener):
    await messages.enviar(pool, "proy", "ana", "bob", "hola")
    libres = pool.get_idle_size()
    gen = event_stream(pool, "proy", "bob", _no_desconectado)
    await gen.__anext__()  # primer evento: el generador queda suspendido en el yield
    await gen.aclose()
    assert espia_listener == {"add": 1, "remove": 1}
    await esperar(lambda: pool.get_idle_size() >= libres)


async def test_escucha_sustituida_durante_la_lectura_inicial_no_emite(
    pool, monkeypatch
):
    mid = await messages.enviar(pool, "proy", "ana", "bob", "hola")
    real = stream_mod.mensajes_pendientes
    leyendo = asyncio.Event()
    soltar = asyncio.Event()
    primera = {"hecha": False}

    async def lenta_la_primera_vez(*a, **k):
        r = await real(*a, **k)
        if not primera["hecha"]:
            primera["hecha"] = True
            leyendo.set()
            await soltar.wait()  # la escucha 1 se queda detenida con su lote ya leído
        return r

    monkeypatch.setattr(stream_mod, "mensajes_pendientes", lenta_la_primera_vez)
    e1 = Escucha(pool)
    try:
        await asyncio.wait_for(leyendo.wait(), PLAZO)
        e2 = Escucha(pool)  # sustituye a e1 (token nuevo)
        try:
            await esperar(lambda: str(mid) in e2.ids())
            soltar.set()
            await asyncio.wait_for(e1.task, PLAZO)  # e1 termina sin emitir
            assert e1.eventos == []
        finally:
            await e2.cerrar()
    finally:
        soltar.set()
        await e1.cerrar()
