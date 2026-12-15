"""Integración del aviso de caducidad al emisor (T-015) contra un Postgres real.

Se omite sin BROKER_TEST_DATABASE_URL. Esquema propio (`broker_test_caducado`).
"""

import os
from pathlib import Path

import asyncpg
import pytest
from services.broker import channels, messages
from services.broker.channels import BROKER_SYSTEM_SENDER
from services.broker.sweeper import barrer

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
        "DROP SCHEMA IF EXISTS broker_test_caducado CASCADE; CREATE SCHEMA broker_test_caducado"
    )
    await admin.close()
    p = await asyncpg.create_pool(
        DB_URL,
        min_size=2,
        max_size=10,
        server_settings={"search_path": "broker_test_caducado,public"},
    )
    await p.execute(MIGRATION.read_text())
    yield p
    await p.close()


async def _canal(pool, nombre="proy", agentes=("ana", "bob")):
    await channels.crear_canal(pool, nombre)
    for a in agentes:
        await channels.unirse(pool, nombre, a)


async def _caducar(pool, ids):
    await pool.execute(
        "UPDATE broker_messages SET expires_at = now() - interval '1 second' "
        "WHERE id = ANY($1)",
        ids,
    )


async def test_mensaje_caducado_avisa_al_emisor(pool):
    await _canal(pool)
    mid = await messages.enviar(pool, "proy", "ana", "bob", "hola")
    await _caducar(pool, [mid])
    res = await barrer(pool)
    assert res["mensajes_caducados"] == 1 and res["avisos_generados"] == 1
    filas = await pool.fetch("SELECT * FROM broker_messages")
    assert len(filas) == 1
    aviso = filas[0]
    assert aviso["kind"] == messages.KIND_CADUCADO
    assert aviso["to_agent"] == "ana"
    assert aviso["from_agent"] == BROKER_SYSTEM_SENDER
    assert aviso["in_reply_to"] == mid
    assert aviso["id"] != mid
    # El aviso vive en el futuro: no se vuelve a barrer de inmediato.
    assert await pool.fetchval(
        "SELECT $1::timestamptz > now()", aviso["expires_at"]
    )


async def test_acuse_y_caducado_caducados_no_generan_nada(pool):
    await _canal(pool)
    cid = await pool.fetchval("SELECT id FROM broker_channels WHERE name='proy'")
    ids = []
    for kind in ("acuse", "respuesta", "caducado"):
        ids.append(
            await pool.fetchval(
                """INSERT INTO broker_messages
                   (channel_id, from_agent, to_agent, body, kind, expires_at)
                   VALUES ($1,'bob','ana','x',$2, now()) RETURNING id""",
                cid,
                kind,
            )
        )
    res = await barrer(pool)
    assert res["mensajes_caducados"] == 3 and res["avisos_generados"] == 0
    assert await pool.fetchval("SELECT count(*) FROM broker_messages") == 0


async def test_limpieza_de_canal_no_deja_avisos(pool):
    await _canal(pool, "viejo")
    await messages.enviar(pool, "viejo", "ana", "bob", "pendiente")
    await channels.salir(pool, "viejo", "ana")
    await pool.execute(
        "UPDATE broker_channels SET created_at = now() - interval '3 days'"
    )
    await pool.execute(
        "UPDATE broker_agents SET joined_at = now() - interval '3 days', "
        "last_listen_at = NULL, left_at = CASE WHEN left_at IS NULL THEN NULL "
        "ELSE now() - interval '3 days' END"
    )
    res = await barrer(pool)
    assert res["canales_eliminados"] == 1
    assert res["mensajes_caducados"] == 0 and res["avisos_generados"] == 0
    assert await pool.fetchval("SELECT count(*) FROM broker_messages") == 0


async def test_migracion_admite_caducado(pool):
    cid = await pool.fetchval(
        "INSERT INTO broker_channels (name) VALUES ('c') RETURNING id"
    )
    await pool.execute(
        "INSERT INTO broker_messages (channel_id, from_agent, to_agent, body, kind, "
        "expires_at) VALUES ($1,'sistema','ana','x','caducado', now())",
        cid,
    )


@pytest.mark.parametrize("nombre", ["sistema", "Sistema", "  SISTEMA "])
async def test_nombre_de_sistema_reservado(pool, nombre):
    await channels.crear_canal(pool, "proy")
    with pytest.raises(ValueError, match="reservado"):
        await channels.unirse(pool, "proy", nombre)


async def test_no_se_puede_enviar_como_sistema(pool):
    await _canal(pool)
    # 'sistema' no puede ser miembro, así que enviar como él falla por la regla de miembro.
    with pytest.raises(ValueError):
        await messages.enviar(pool, "proy", BROKER_SYSTEM_SENDER, "bob", "falso aviso")
