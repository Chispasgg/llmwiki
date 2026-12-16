"""Flujo completo de las rutas del broker contra un Postgres real.

Se omite sin BROKER_TEST_DATABASE_URL. Esquema propio (`broker_test_routes`).
El flujo SSE largo se prueba en test_broker_stream_db.py (httpx no hace streaming
sobre ASGITransport).
"""

import asyncio
import os
from pathlib import Path

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from routes import broker as broker_routes
from services.broker import channels

DB_URL = os.environ.get("BROKER_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DB_URL, reason="BROKER_TEST_DATABASE_URL no definida"
)

MIGRATION = (
    Path(__file__).parent.parent / "api" / "db" / "migrations" / "027_broker.sql"
)
B = "/v1/broker"


@pytest.fixture
async def pool():
    admin = await asyncpg.connect(DB_URL)
    await admin.execute(
        "DROP SCHEMA IF EXISTS broker_test_routes CASCADE; CREATE SCHEMA broker_test_routes"
    )
    await admin.close()
    p = await asyncpg.create_pool(
        DB_URL,
        min_size=2,
        max_size=10,
        server_settings={"search_path": "broker_test_routes,public"},
    )
    await p.execute(MIGRATION.read_text())
    yield p
    await p.close()


@pytest.fixture
async def client(pool):
    app = FastAPI()
    app.include_router(broker_routes.router)
    app.state.pool = pool
    app.state.broker_pool = pool  # estos tests no abren flujos: da igual cuál
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


async def _unir(client, canal, nombre):
    r = await client.post(f"{B}/join", json={"canal": canal, "nombre": nombre})
    assert r.status_code == 200
    return r.json()["nombre_asignado"]


async def test_flujo_completo(client):
    r = await client.post(f"{B}/channels", json={"name": "proy"})
    assert r.status_code == 200
    canal_id = r.json()["id"]
    assert (await client.post(f"{B}/channels", json={"name": "proy"})).json()[
        "id"
    ] == canal_id

    assert await _unir(client, "proy", "ana") == "ana"
    assert await _unir(client, "proy", "bob") == "bob"
    assert await _unir(client, "proy", "bob") == "bob-2"

    lista = (await client.get(f"{B}/channels")).json()
    assert lista == [
        {"id": canal_id, "name": "proy", "agentes": ["ana", "bob", "bob-2"]}
    ]

    r = await client.post(
        f"{B}/messages",
        json={"canal": "proy", "de": "ana", "para": "bob", "body": "hola"},
    )
    assert r.status_code == 200
    mid = r.json()["id"]

    r = await client.post(f"{B}/messages/{mid}/ack", json={"nombre": "bob"})
    assert r.status_code == 200
    ack = r.json()
    assert (
        ack["era_mensaje"]
        and ack["emisor_original"] == "ana"
        and ack["canal"] == "proy"
    )
    assert ack["acuse_id"]

    r = await client.post(
        f"{B}/messages/{mid}/reply",
        json={"canal": "proy", "de": "bob", "para": "ana", "body": "resultado"},
    )
    assert r.status_code == 200 and r.json()["id"]

    r = await client.post(f"{B}/leave", json={"canal": "proy", "nombre": "bob-2"})
    assert r.status_code == 204
    lista = (await client.get(f"{B}/channels")).json()
    assert lista[0]["agentes"] == ["ana", "bob"]


async def test_errores_http_reales(client):
    assert (
        await client.post(f"{B}/join", json={"canal": "nada", "nombre": "a"})
    ).status_code == 404
    await client.post(f"{B}/channels", json={"name": "proy"})
    await _unir(client, "proy", "ana")
    await _unir(client, "proy", "bob")
    # nombre vacío y destinatario ausente -> 422
    assert (
        await client.post(f"{B}/join", json={"canal": "proy", "nombre": ""})
    ).status_code == 422
    r = await client.post(
        f"{B}/messages",
        json={"canal": "proy", "de": "ana", "para": "fantasma", "body": "x"},
    )
    assert r.status_code == 422 and "no está presente" in r.json()["detail"]
    mid = (
        await client.post(
            f"{B}/messages",
            json={"canal": "proy", "de": "ana", "para": "bob", "body": "x"},
        )
    ).json()["id"]
    # solo el destinatario acusa -> 403; id inexistente -> 404
    assert (
        await client.post(f"{B}/messages/{mid}/ack", json={"nombre": "ana"})
    ).status_code == 403
    nuevo = "00000000-0000-4000-8000-000000000000"
    assert (
        await client.post(f"{B}/messages/{nuevo}/ack", json={"nombre": "bob"})
    ).status_code == 404


async def test_cuerpo_mayor_que_el_maximo_422(client, pool):
    await pool.execute("UPDATE broker_settings SET max_body_bytes = 5")
    await client.post(f"{B}/channels", json={"name": "proy"})
    await _unir(client, "proy", "ana")
    await _unir(client, "proy", "bob")
    r = await client.post(
        f"{B}/messages",
        json={"canal": "proy", "de": "ana", "para": "bob", "body": "123456"},
    )
    assert r.status_code == 422 and "máximo" in r.json()["detail"]


async def test_stream_errores_previos_al_flujo(client, pool):
    p = {"canal": "nada", "agente": "ana"}
    assert (await client.get(f"{B}/stream", params=p)).status_code == 404
    await client.post(f"{B}/channels", json={"name": "proy"})
    p = {"canal": "proy", "agente": "ana"}
    assert (await client.get(f"{B}/stream", params=p)).status_code == 422  # no unido


async def test_comprobar_miembro(pool):
    await channels.crear_canal(pool, "proy")
    await channels.unirse(pool, "proy", "ana")
    await channels.comprobar_miembro(pool, "proy", "ana")
    await channels.salir(pool, "proy", "ana")
    with pytest.raises(ValueError):
        await channels.comprobar_miembro(pool, "proy", "ana")


async def test_settings_hot_reload(pool):
    # PUT persiste y el servicio usa el valor nuevo en la siguiente lectura (sin reinicio).
    from deps import require_superadmin
    from services.broker.settings import get_settings

    app = FastAPI()
    app.include_router(broker_routes.admin_router)
    app.state.pool = pool
    app.dependency_overrides[require_superadmin] = lambda: "sa"
    transport = httpx.ASGITransport(app=app, client=("8.8.8.8", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        assert (await c.get(f"{B}/settings")).json()["heartbeat_seconds"] == 20
        r = await c.put(
            f"{B}/settings", json={"heartbeat_seconds": 7, "max_body_bytes": 123}
        )
        assert r.status_code == 200
        assert (await get_settings(pool)).heartbeat_seconds == 7
        assert (await get_settings(pool)).max_body_bytes == 123
        assert (await get_settings(pool)).msg_expiry_seconds == 21600  # no tocado
        assert (await c.get(f"{B}/settings")).json()["heartbeat_seconds"] == 7
        assert (
            await c.put(f"{B}/settings", json={"heartbeat_seconds": 0})
        ).status_code == 422
        assert (await get_settings(pool)).heartbeat_seconds == 7
        updated = await pool.fetchval(
            "SELECT updated_at > now() - interval '1 minute' FROM broker_settings"
        )
        assert updated


async def _get(c, url, params):
    # Con plazo: si el endpoint se colgara (p. ej. esperando una conexión sin límite)
    # el test falla en vez de quedarse bloqueado.
    return await asyncio.wait_for(c.get(url, params=params), 10)


async def _pool_de_escuchas(max_size):
    return await asyncpg.create_pool(
        DB_URL,
        min_size=1,
        max_size=max_size,
        server_settings={"search_path": "broker_test_routes,public"},
    )


async def test_stream_503_con_pool_de_escuchas_lleno_y_endpoints_cortos_siguen(
    pool, monkeypatch
):
    monkeypatch.setattr(broker_routes.settings, "BROKER_STREAM_ACQUIRE_TIMEOUT", 0.3)
    bp = await _pool_de_escuchas(2)
    app = FastAPI()
    app.include_router(broker_routes.router)
    app.state.pool = pool
    app.state.broker_pool = bp
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            await c.post(f"{B}/channels", json={"name": "proy"})
            await _unir(c, "proy", "ana")
            params = {"canal": "proy", "agente": "ana"}

            # Una escucha en curso ocupa 1 de 2: la última conexión se reserva para
            # las consultas de las escuchas => 503 para una nueva.
            async with bp.acquire():
                assert (await _get(c, f"{B}/stream", params)).status_code == 503
                # Los endpoints cortos usan el pool principal y no se enteran.
                assert (await c.get(f"{B}/channels")).status_code == 200
                assert (await _unir(c, "proy", "bob")) == "bob"

            # Pool agotado del todo: expira la espera y también 503.
            async with bp.acquire(), bp.acquire():
                assert (await _get(c, f"{B}/stream", params)).status_code == 503
                assert (await c.get(f"{B}/channels")).status_code == 200
    finally:
        await bp.close()


async def test_put_settings_con_invariante_cruzado_roto_es_422(pool):
    from deps import require_superadmin

    app = FastAPI()
    app.include_router(broker_routes.admin_router)
    app.state.pool = pool
    app.dependency_overrides[require_superadmin] = lambda: "sa"
    transport = httpx.ASGITransport(app=app, client=("8.8.8.8", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.put(f"{B}/settings", json={"presence_timeout_seconds": 30})
        assert r.status_code == 422 and "al menos el doble" in r.json()["detail"]
        r = await c.put(f"{B}/settings", json={"heartbeat_seconds": 61})
        assert r.status_code == 422
        r = await c.put(
            f"{B}/settings",
            json={"heartbeat_seconds": 10, "presence_timeout_seconds": 20},
        )
        assert r.status_code == 200 and r.json()["presence_timeout_seconds"] == 20
