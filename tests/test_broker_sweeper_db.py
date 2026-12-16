"""Integración de api/services/broker/sweeper.py contra un Postgres real.

Se omite sin BROKER_TEST_DATABASE_URL. Esquema propio (`broker_test_sweeper`).
Los tiempos se simulan envejeciendo las filas con UPDATE; presencia por defecto
900 s y limpieza de canal por defecto 86400 s.
"""

import asyncio
import os
from pathlib import Path

import asyncpg
import pytest
from services.broker import channels, messages
from services.broker.settings import get_settings
from services.broker.sweeper import _barrer_en, barrer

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
        "DROP SCHEMA IF EXISTS broker_test_sweeper CASCADE; CREATE SCHEMA broker_test_sweeper"
    )
    await admin.close()
    p = await asyncpg.create_pool(
        DB_URL,
        min_size=2,
        max_size=10,
        server_settings={"search_path": "broker_test_sweeper,public"},
    )
    await p.execute(MIGRATION.read_text())
    yield p
    await p.close()


async def _canal(pool, nombre, agentes=("ana", "bob")):
    await channels.crear_canal(pool, nombre)
    for a in agentes:
        await channels.unirse(pool, nombre, a)


async def _envejecer_canal(pool, nombre, intervalo):
    """Retrasa created_at del canal y toda la actividad de sus agentes."""
    await pool.execute(
        "UPDATE broker_channels SET created_at = now() - ($2::text)::interval WHERE name = $1",
        nombre,
        intervalo,
    )
    await pool.execute(
        """
        UPDATE broker_agents SET joined_at = now() - ($2::text)::interval,
               last_listen_at = CASE WHEN last_listen_at IS NULL THEN NULL
                                     ELSE now() - ($2::text)::interval END,
               left_at = CASE WHEN left_at IS NULL THEN NULL
                              ELSE now() - ($2::text)::interval END
        WHERE channel_id = (SELECT id FROM broker_channels WHERE name = $1)
        """,
        nombre,
        intervalo,
    )


async def _existe(pool, nombre):
    return bool(
        await pool.fetchval(
            "SELECT count(*) FROM broker_channels WHERE name = $1", nombre
        )
    )


async def test_mensajes_caducados_se_borran_y_los_vivos_no(pool):
    await _canal(pool, "proy")
    vivo = await messages.enviar(pool, "proy", "ana", "bob", "vivo")
    caducado = await messages.enviar(pool, "proy", "ana", "bob", "viejo")
    justo = await messages.enviar(pool, "proy", "ana", "bob", "borde")
    await pool.execute(
        "UPDATE broker_messages SET expires_at = now() - interval '1 second' WHERE id = ANY($1)",
        [caducado, justo],
    )
    res = await barrer(pool)
    assert res["mensajes_caducados"] == 2
    ids = {r["id"] for r in await pool.fetch("SELECT id FROM broker_messages WHERE kind = 'mensaje'")}
    assert ids == {vivo}


async def test_canal_con_agente_presente_no_se_toca(pool):
    await _canal(pool, "proy")
    await _envejecer_canal(pool, "proy", "3 days")
    # Un agente vuelve a escuchar: presente aunque el canal sea viejo.
    await pool.execute(
        "UPDATE broker_agents SET last_listen_at = now() WHERE name = 'ana'"
    )
    res = await barrer(pool)
    assert res["canales_eliminados"] == 0 and await _existe(pool, "proy")


async def test_canal_abandonado_se_borra_con_agentes_y_mensajes(pool):
    await _canal(pool, "viejo")
    await messages.enviar(pool, "viejo", "ana", "bob", "pendiente")
    await channels.salir(pool, "viejo", "ana")
    await _envejecer_canal(pool, "viejo", "3 days")  # bob expirado, ana salida
    await _canal(pool, "otro", agentes=("zoe",))
    res = await barrer(pool)
    assert res == {"mensajes_caducados": 0, "avisos_generados": 0, "canales_eliminados": 1}
    assert not await _existe(pool, "viejo") and await _existe(pool, "otro")
    assert await pool.fetchval("SELECT count(*) FROM broker_messages") == 0
    assert (
        await pool.fetchval(
            "SELECT count(*) FROM broker_agents WHERE name IN ('ana','bob')"
        )
        == 0
    )
    assert await pool.fetchval("SELECT count(*) FROM broker_agents") == 1  # zoe


async def test_canal_sin_agentes_se_borra_solo_pasado_el_cleanup(pool):
    await channels.crear_canal(pool, "vacio_viejo")
    await channels.crear_canal(pool, "vacio_nuevo")
    await pool.execute(
        "UPDATE broker_channels SET created_at = now() - interval '3 days' WHERE name = 'vacio_viejo'"
    )
    res = await barrer(pool)
    assert res["canales_eliminados"] == 1
    assert not await _existe(pool, "vacio_viejo") and await _existe(pool, "vacio_nuevo")


async def test_actividad_reciente_protege_el_canal(pool):
    # Agente expirado (no presente) pero con actividad dentro del cleanup.
    await _canal(pool, "a", agentes=("ana",))
    await _envejecer_canal(pool, "a", "3 days")
    await pool.execute(
        "UPDATE broker_agents SET last_listen_at = now() - interval '20 minutes'"
    )
    # Agente que salió hace poco en un canal viejo.
    await _canal(pool, "b", agentes=("bob",))
    await channels.salir(pool, "b", "bob")
    await pool.execute(
        "UPDATE broker_channels SET created_at = now() - interval '3 days' WHERE name = 'b'"
    )
    await pool.execute(
        "UPDATE broker_agents SET joined_at = now() - interval '3 days', "
        "last_listen_at = now() - interval '3 days' WHERE name = 'bob'"
    )
    res = await barrer(pool)
    assert res["canales_eliminados"] == 0
    assert await _existe(pool, "a") and await _existe(pool, "b")


async def test_cleanup_se_lee_de_settings_en_caliente(pool):
    await _canal(pool, "proy", agentes=("ana",))
    await _envejecer_canal(pool, "proy", "2 hours")
    assert (await barrer(pool))["canales_eliminados"] == 0  # cleanup 24 h
    await pool.execute("UPDATE broker_settings SET channel_cleanup_seconds = 3600")
    assert (await barrer(pool))["canales_eliminados"] == 1


async def test_barrido_idempotente_y_contadores_cero(pool):
    await _canal(pool, "proy")
    assert await barrer(pool) == {
        "mensajes_caducados": 0,
        "avisos_generados": 0,
        "canales_eliminados": 0,
    }


async def test_no_borra_canal_que_una_union_tiene_bloqueado(pool):
    # `unirse` bloquea la fila del canal: el barrido lo salta (SKIP LOCKED) en vez de
    # decidir sobre una foto que la unión está a punto de invalidar.
    await channels.crear_canal(pool, "proy")
    await pool.execute(
        "UPDATE broker_channels SET created_at = now() - interval '3 days'"
    )
    async with pool.acquire() as holder:
        async with holder.transaction():
            await holder.execute(
                "SELECT 1 FROM broker_channels WHERE name = 'proy' FOR UPDATE"
            )
            res = await asyncio.wait_for(barrer(pool), 5)
    assert res["canales_eliminados"] == 0 and await _existe(pool, "proy")
    assert (await barrer(pool))["canales_eliminados"] == 1  # ya liberado


async def test_presencia_protege_aunque_el_cleanup_sea_menor_que_el_timeout(pool):
    # cleanup 60 s < presencia 900 s: la actividad del agente (hace 5 min) ya cuenta
    # como «antigua», así que solo la presencia puede proteger el canal.
    await pool.execute(
        "UPDATE broker_settings SET channel_cleanup_seconds = 60, presence_timeout_seconds = 900"
    )
    await _canal(pool, "proy", agentes=("ana",))
    await _envejecer_canal(pool, "proy", "1 hour")
    await pool.execute(
        "UPDATE broker_agents SET last_listen_at = now() - interval '5 minutes'"
    )
    assert (await barrer(pool))["canales_eliminados"] == 0 and await _existe(
        pool, "proy"
    )
    await pool.execute(
        "UPDATE broker_settings SET presence_timeout_seconds = 60"
    )  # ahora expirado
    assert (await barrer(pool))["canales_eliminados"] == 1


async def test_caducidad_en_el_limite_exacto(pool):
    # Referencia temporal común: expires_at == ahora cuenta como caducado (<=),
    # un microsegundo más tarde sigue vivo.
    from datetime import timedelta

    await _canal(pool, "proy")
    ahora = await pool.fetchval("SELECT statement_timestamp()")
    ids = {}
    for etiqueta, delta in (("antes", -1), ("justo", 0), ("despues", 1)):
        mid = await messages.enviar(pool, "proy", "ana", "bob", etiqueta)
        await pool.execute(
            "UPDATE broker_messages SET expires_at = $2 WHERE id = $1",
            mid,
            ahora + timedelta(microseconds=delta),
        )
        ids[etiqueta] = mid
    cfg = await get_settings(pool)
    async with pool.acquire() as conn:
        async with conn.transaction():
            res = await _barrer_en(conn, cfg, ahora)
    assert res["mensajes_caducados"] == 2
    vivos = {r["id"] for r in await pool.fetch("SELECT id FROM broker_messages WHERE kind = 'mensaje'")}
    assert vivos == {ids["despues"]}


async def test_actualizacion_de_escucha_concurrente_serializa_con_el_barrido(pool):
    # Un refresco de escucha (UPDATE de broker_agents) sin confirmar sobre un canal
    # candidato: el barrido debe esperar a que se confirme y ver al agente presente,
    # en vez de decidir sobre una foto antigua y borrar el canal.
    await _canal(pool, "proy", agentes=("ana",))
    await _envejecer_canal(pool, "proy", "3 days")
    async with pool.acquire() as escucha:
        tx = escucha.transaction()
        await tx.start()
        await escucha.execute("UPDATE broker_agents SET last_listen_at = now()")
        barrido = asyncio.create_task(barrer(pool))
        await asyncio.sleep(0.5)  # el barrido llega a bloquear a los agentes
        assert not barrido.done()  # esperando al bloqueo de la fila del agente
        await tx.commit()
    res = await asyncio.wait_for(barrido, 5)
    assert res["canales_eliminados"] == 0 and await _existe(pool, "proy")
