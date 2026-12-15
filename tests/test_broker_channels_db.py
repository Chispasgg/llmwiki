"""Integración de api/services/broker/channels.py contra un Postgres real.

Se omite sin BROKER_TEST_DATABASE_URL. Usa un esquema propio (`broker_test`,
recreado en cada ejecución) para no tocar otras tablas de esa BD.
"""

import asyncio
import os
from pathlib import Path

import asyncpg
import pytest
from services.broker import channels
from services.broker.channels import CanalNoEncontrado

DB_URL = os.environ.get("BROKER_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DB_URL, reason="BROKER_TEST_DATABASE_URL no definida"
)

MIGRATION = (
    Path(__file__).parent.parent / "api" / "db" / "migrations" / "027_broker.sql"
)


@pytest.fixture
async def pool():
    admin = await asyncpg.connect(DB_URL)
    await admin.execute(
        "DROP SCHEMA IF EXISTS broker_test CASCADE; CREATE SCHEMA broker_test"
    )
    await admin.close()
    p = await asyncpg.create_pool(
        DB_URL,
        min_size=2,
        max_size=10,
        server_settings={"search_path": "broker_test,public"},
    )
    await p.execute(MIGRATION.read_text())
    yield p
    await p.close()


async def test_crear_canal_idempotente(pool):
    a = await channels.crear_canal(pool, "proy")
    b = await channels.crear_canal(pool, "proy")
    assert a == b


async def test_unirse_canal_inexistente(pool):
    with pytest.raises(CanalNoEncontrado):
        await channels.unirse(pool, "nada", "x")


async def test_unirse_nombre_obligatorio(pool):
    await channels.crear_canal(pool, "proy")
    for nombre in (None, "", "  "):
        with pytest.raises(ValueError):
            await channels.unirse(pool, "proy", nombre)


async def test_unirse_dedup_sufijo(pool):
    await channels.crear_canal(pool, "proy")
    assert await channels.unirse(pool, "proy", "ana") == "ana"
    assert await channels.unirse(pool, "proy", "ana") == "ana-2"
    assert await channels.unirse(pool, "proy", "ana") == "ana-3"


async def test_unirse_concurrente_no_colisiona(pool):
    await channels.crear_canal(pool, "proy")
    nombres = await asyncio.gather(
        *(channels.unirse(pool, "proy", "ana") for _ in range(5))
    )
    assert sorted(nombres) == ["ana", "ana-2", "ana-3", "ana-4", "ana-5"]


async def test_salir_y_reactivacion(pool):
    await channels.crear_canal(pool, "proy")
    await channels.unirse(pool, "proy", "ana")
    await channels.salir(pool, "proy", "ana")
    await channels.salir(pool, "proy", "ana")  # idempotente
    await channels.salir(pool, "proy", "nadie")  # inexistente: no falla
    assert [c["agentes"] for c in await channels.listar_canales(pool)] == [[]]
    assert await channels.unirse(pool, "proy", "ana") == "ana"  # reutiliza nombre
    assert [c["agentes"] for c in await channels.listar_canales(pool)] == [["ana"]]


async def test_presencia_por_timeout(pool):
    ch = await channels.crear_canal(pool, "proy")
    await channels.unirse(pool, "proy", "ana")
    await pool.execute(
        "UPDATE broker_agents SET last_listen_at = now() - interval '2 hours'"
    )
    assert await channels.agentes_presentes(pool, ch["id"]) == []
    # Expirado => el nombre se reutiliza sin sufijo.
    assert await channels.unirse(pool, "proy", "ana") == "ana"
    assert await channels.agentes_presentes(pool, ch["id"]) == ["ana"]


async def test_salir_limpia_token(pool):
    await channels.crear_canal(pool, "proy")
    await channels.unirse(pool, "proy", "ana")
    await pool.execute("UPDATE broker_agents SET listen_token = gen_random_uuid()")
    await channels.salir(pool, "proy", "ana")
    row = await pool.fetchrow("SELECT left_at, listen_token FROM broker_agents")
    assert row["left_at"] is not None and row["listen_token"] is None
