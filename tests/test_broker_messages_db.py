"""Integración de api/services/broker/messages.py contra un Postgres real.

Se omite sin BROKER_TEST_DATABASE_URL. Esquema propio (`broker_test_msgs`).
"""

import os
import uuid
from pathlib import Path

import asyncpg
import pytest
from services.broker import channels, messages
from services.broker.channels import CanalNoEncontrado
from services.broker.messages import MensajeNoEncontrado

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
        "DROP SCHEMA IF EXISTS broker_test_msgs CASCADE; CREATE SCHEMA broker_test_msgs"
    )
    await admin.close()
    p = await asyncpg.create_pool(
        DB_URL,
        min_size=2,
        max_size=10,
        server_settings={"search_path": "broker_test_msgs,public"},
    )
    await p.execute(MIGRATION.read_text())
    await channels.crear_canal(p, "proy")
    await channels.unirse(p, "proy", "ana")
    await channels.unirse(p, "proy", "bob")
    yield p
    await p.close()


async def _count(pool, kind=None):
    if kind:
        return await pool.fetchval(
            "SELECT count(*) FROM broker_messages WHERE kind = $1", kind
        )
    return await pool.fetchval("SELECT count(*) FROM broker_messages")


async def test_enviar_ok_y_expires_at(pool):
    mid = await messages.enviar(pool, "proy", "ana", "bob", "hola")
    row = await pool.fetchrow("SELECT * FROM broker_messages WHERE id = $1", mid)
    assert (row["kind"], row["in_reply_to"], row["from_agent"], row["to_agent"]) == (
        "mensaje",
        None,
        "ana",
        "bob",
    )
    delta = (row["expires_at"] - row["created_at"]).total_seconds()
    assert 21599 < delta < 21601  # default 6 h


async def test_expires_at_usa_setting(pool):
    await pool.execute("UPDATE broker_settings SET msg_expiry_seconds = 60")
    mid = await messages.enviar(pool, "proy", "ana", "bob", "hola")
    delta = await pool.fetchval(
        "SELECT extract(epoch FROM expires_at - created_at) FROM broker_messages WHERE id=$1",
        mid,
    )
    assert 59 < delta < 61


async def test_enviar_rechaza_destinatario_ausente_o_inexistente(pool):
    with pytest.raises(ValueError, match="no está presente"):
        await messages.enviar(pool, "proy", "ana", "fantasma", "hola")
    await channels.salir(pool, "proy", "bob")
    with pytest.raises(ValueError, match="no está presente"):
        await messages.enviar(pool, "proy", "ana", "bob", "hola")
    assert await _count(pool) == 0


async def test_enviar_rechaza_emisor_no_miembro_y_canal_inexistente(pool):
    with pytest.raises(ValueError, match="no es miembro"):
        await messages.enviar(pool, "proy", "intruso", "bob", "hola")
    with pytest.raises(CanalNoEncontrado):
        await messages.enviar(pool, "otro", "ana", "bob", "hola")


async def test_enviar_rechaza_cuerpo_grande_o_vacio(pool):
    await pool.execute("UPDATE broker_settings SET max_body_bytes = 10")
    await messages.enviar(pool, "proy", "ana", "bob", "a" * 10)
    with pytest.raises(ValueError, match="máximo"):
        await messages.enviar(pool, "proy", "ana", "bob", "a" * 11)
    with pytest.raises(ValueError):
        await messages.enviar(pool, "proy", "ana", "bob", "  ")


async def test_acusar_borra_y_genera_acuse_al_emisor(pool):
    mid = await messages.enviar(pool, "proy", "ana", "bob", "hola")
    res = await messages.acusar(pool, mid, "bob")
    assert res["era_mensaje"] and res["emisor_original"] == "ana"
    assert res["canal"] == "proy"
    assert (
        await pool.fetchval("SELECT count(*) FROM broker_messages WHERE id=$1", mid)
        == 0
    )
    acuse = await pool.fetchrow(
        "SELECT * FROM broker_messages WHERE id = $1", res["acuse_id"]
    )
    assert (
        acuse["kind"],
        acuse["from_agent"],
        acuse["to_agent"],
        acuse["in_reply_to"],
    ) == (
        "acuse",
        "bob",
        "ana",
        mid,
    )


async def test_acusar_solo_el_destinatario(pool):
    mid = await messages.enviar(pool, "proy", "ana", "bob", "hola")
    with pytest.raises(PermissionError):
        await messages.acusar(pool, mid, "ana")
    assert await _count(pool, "mensaje") == 1  # intacto
    assert await _count(pool, "acuse") == 0


async def test_acusar_inexistente_o_id_invalido(pool):
    with pytest.raises(MensajeNoEncontrado):
        await messages.acusar(pool, uuid.uuid4(), "bob")
    with pytest.raises(ValueError):
        await messages.acusar(pool, "no-uuid", "bob")


async def test_acusar_acuse_o_respuesta_no_genera_nada(pool):
    mid = await messages.enviar(pool, "proy", "ana", "bob", "hola")
    acuse_id = (await messages.acusar(pool, mid, "bob"))["acuse_id"]
    res = await messages.acusar(pool, acuse_id, "ana")
    assert res["acuse_id"] is None and not res["era_mensaje"]
    assert await _count(pool) == 0

    rid = await messages.responder(pool, "proy", "bob", "ana", mid, "resultado")
    res = await messages.acusar(pool, rid, "ana")
    assert res["acuse_id"] is None and not res["era_mensaje"]
    assert await _count(pool) == 0


async def test_acusar_doble_el_segundo_falla(pool):
    mid = await messages.enviar(pool, "proy", "ana", "bob", "hola")
    await messages.acusar(pool, mid, "bob")
    with pytest.raises(MensajeNoEncontrado):
        await messages.acusar(pool, mid, "bob")
    assert await _count(pool, "acuse") == 1


async def test_responder_sin_original_ni_destinatario_presente(pool):
    mid = await messages.enviar(pool, "proy", "ana", "bob", "hola")
    await messages.acusar(pool, mid, "bob")  # el original ya no existe
    await channels.salir(pool, "proy", "ana")  # y el emisor ya no está presente
    rid = await messages.responder(pool, "proy", "bob", "ana", mid, "listo")
    row = await pool.fetchrow("SELECT * FROM broker_messages WHERE id = $1", rid)
    assert (row["kind"], row["in_reply_to"], row["to_agent"]) == (
        "respuesta",
        mid,
        "ana",
    )


async def test_responder_valida_entrada(pool):
    mid = uuid.uuid4()
    with pytest.raises(ValueError, match="no es miembro"):
        await messages.responder(pool, "proy", "intruso", "ana", mid, "x")
    with pytest.raises(ValueError):
        await messages.responder(pool, "proy", "bob", "ana", "no-uuid", "x")
    with pytest.raises(ValueError):
        await messages.responder(pool, "proy", "bob", "ana", mid, "")
    with pytest.raises(CanalNoEncontrado):
        await messages.responder(pool, "otro", "bob", "ana", mid, "x")


async def test_pendientes_filtra_destinatario_caducados_y_ordena(pool):
    ch = await channels.crear_canal(pool, "proy")
    m1 = await messages.enviar(pool, "proy", "ana", "bob", "uno")
    m2 = await messages.enviar(pool, "proy", "ana", "bob", "dos")
    await messages.enviar(pool, "proy", "bob", "ana", "para ana")
    caducado = await messages.enviar(pool, "proy", "ana", "bob", "viejo")
    await pool.execute(
        "UPDATE broker_messages SET expires_at = now() - interval '1 second' WHERE id = $1",
        caducado,
    )
    pend = await messages.mensajes_pendientes(pool, ch["id"], "bob")
    assert [p["id"] for p in pend] == [m1, m2]
    assert {
        "id",
        "from_agent",
        "to_agent",
        "body",
        "kind",
        "in_reply_to",
        "created_at",
    } <= set(pend[0])


async def test_acusar_mensaje_caducado_no_actua(pool):
    mid = await messages.enviar(pool, "proy", "ana", "bob", "hola")
    await pool.execute(
        "UPDATE broker_messages SET expires_at = now() - interval '1 second' WHERE id = $1",
        mid,
    )
    with pytest.raises(MensajeNoEncontrado):
        await messages.acusar(pool, mid, "bob")
    # No se borra (lo purga el barrido) ni se crea acuse.
    assert await _count(pool, "mensaje") == 1
    assert await _count(pool, "acuse") == 0
