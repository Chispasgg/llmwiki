"""update_settings contra un Postgres real: invariante cruzado y concurrencia.

Se omite sin BROKER_TEST_DATABASE_URL. Esquema propio (`broker_test_settings`).
"""

import asyncio
import os
from pathlib import Path

import asyncpg
import pytest
from services.broker.settings import get_settings, update_settings

DB_URL = os.environ.get("BROKER_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DB_URL, reason="BROKER_TEST_DATABASE_URL no definida"
)

MIGRATIONS = Path(__file__).parent.parent / "api" / "db" / "migrations"


@pytest.fixture
async def pool():
    admin = await asyncpg.connect(DB_URL)
    await admin.execute(
        "DROP SCHEMA IF EXISTS broker_test_settings CASCADE; CREATE SCHEMA broker_test_settings"
    )
    await admin.close()
    p = await asyncpg.create_pool(
        DB_URL,
        min_size=2,
        max_size=10,
        server_settings={"search_path": "broker_test_settings,public"},
    )
    await p.execute((MIGRATIONS / "027_broker.sql").read_text())
    yield p
    await p.close()


async def test_enviar_solo_la_presencia_valida_contra_el_latido_de_bd(pool):
    with pytest.raises(ValueError, match="al menos el doble"):
        await update_settings(pool, presence_timeout_seconds=39)  # latido 20 en BD
    assert (await get_settings(pool)).presence_timeout_seconds == 900  # intacto
    s = await update_settings(pool, presence_timeout_seconds=40)
    assert s.presence_timeout_seconds == 40


async def test_enviar_solo_el_latido_valida_contra_la_presencia_de_bd(pool):
    await update_settings(pool, presence_timeout_seconds=100)
    with pytest.raises(ValueError, match="al menos el doble"):
        await update_settings(pool, heartbeat_seconds=51)
    assert (await get_settings(pool)).heartbeat_seconds == 20
    assert (await update_settings(pool, heartbeat_seconds=50)).heartbeat_seconds == 50


async def test_latido_maximo_60(pool):
    with pytest.raises(ValueError, match="entre 1 y 60"):
        await update_settings(pool, heartbeat_seconds=61)
    assert (await update_settings(pool, heartbeat_seconds=60)).heartbeat_seconds == 60


async def test_put_concurrentes_no_pueden_romper_el_invariante(pool):
    # Cada cambio es válido por sí solo contra el estado inicial (latido 20, presencia
    # 100), pero juntos (latido 50 y presencia 60) lo rompen: el FOR UPDATE obliga a
    # que el segundo vea el primero. Se repite para dar al intercalado la oportunidad
    # de producirse.
    for _ in range(20):
        await pool.execute(
            "UPDATE broker_settings SET heartbeat_seconds = 20, presence_timeout_seconds = 100"
        )
        resultados = await asyncio.gather(
            update_settings(pool, heartbeat_seconds=50),
            update_settings(pool, presence_timeout_seconds=60),
            return_exceptions=True,
        )
        s = await get_settings(pool)
        assert s.presence_timeout_seconds >= 2 * s.heartbeat_seconds, resultados
        assert sum(isinstance(r, ValueError) for r in resultados) == 1
