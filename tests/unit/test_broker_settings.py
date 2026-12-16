"""Tests de api/services/broker/settings.py (sin BD: pool simulado)."""

import pytest
from config import settings as app_settings
from services.broker.settings import BrokerSettings, effective_settings, update_settings


def test_effective_settings_none_uses_config_defaults():
    s = effective_settings(None)
    assert s == BrokerSettings(
        msg_expiry_seconds=app_settings.BROKER_MSG_EXPIRY_SECONDS,
        channel_cleanup_seconds=app_settings.BROKER_CHANNEL_CLEANUP_SECONDS,
        presence_timeout_seconds=app_settings.BROKER_PRESENCE_TIMEOUT_SECONDS,
        heartbeat_seconds=app_settings.BROKER_HEARTBEAT_SECONDS,
        max_body_bytes=app_settings.BROKER_MAX_BODY_BYTES,
    )
    assert s.msg_expiry_seconds == 21600
    assert s.max_body_bytes == 65536


def test_effective_settings_row_overrides_defaults():
    row = {
        "msg_expiry_seconds": 11,
        "channel_cleanup_seconds": 22,
        "presence_timeout_seconds": 33,
        "heartbeat_seconds": 44,
        "max_body_bytes": 55,
        "updated_at": "ignorado",
    }
    assert effective_settings(row) == BrokerSettings(11, 22, 33, 44, 55)


class _Conn:
    def __init__(self, pool):
        self.pool = pool

    def transaction(self):
        return _Ctx()

    async def execute(self, sql, *args):
        self.pool.executed.append((sql, args))

    async def fetchrow(self, sql, *args):
        return self.pool.row


class _Ctx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Pool:
    """Pool simulado: `row` es la fila actual de broker_settings (None = sin fila)."""

    def __init__(self, row=None):
        self.executed = []
        self.row = row

    def acquire(self):
        pool = self

        class _A:
            async def __aenter__(self):
                return _Conn(pool)

            async def __aexit__(self, *a):
                return False

        return _A()

    async def execute(self, sql, *args):
        self.executed.append((sql, args))

    async def fetchrow(self, sql, *args):
        return self.row


@pytest.mark.parametrize(
    "campos",
    [
        {"msg_expiry_seconds": 0},
        {"heartbeat_seconds": 61},
        {"heartbeat_seconds": 301},
        {"max_body_bytes": 10 * 1024 * 1024 + 1},
        {"msg_expiry_seconds": 7 * 24 * 3600 + 1},
        {"heartbeat_seconds": True},
        {"heartbeat_seconds": "5"},
        {"id; DROP TABLE x": 1},
    ],
)
async def test_update_settings_rejects_invalid(campos):
    pool = _Pool()
    with pytest.raises(ValueError):
        await update_settings(pool, **campos)
    assert pool.executed == []


async def test_update_settings_persists_only_given_fields():
    pool = _Pool()
    s = await update_settings(pool, heartbeat_seconds=5, max_body_bytes=100)
    sql, args = pool.executed[0]
    assert "heartbeat_seconds = $1" in sql and "max_body_bytes = $2" in sql
    assert "updated_at = now()" in sql and "msg_expiry" not in sql
    assert args == (5, 100)
    assert isinstance(s, BrokerSettings)


def test_heartbeat_maximo_es_60_por_debajo_del_stream_timeout_del_puente():
    from services.broker.settings import _RANGES

    assert _RANGES["heartbeat_seconds"] == (1, 60)  # el puente da 90 s por defecto


# ── Invariante cruzado: presence_timeout >= 2 * heartbeat ────────────────────

# Fila actual de BD: heartbeat 20, presencia 900 (los defaults).
FILA = {
    "msg_expiry_seconds": 21600,
    "channel_cleanup_seconds": 86400,
    "presence_timeout_seconds": 900,
    "heartbeat_seconds": 20,
    "max_body_bytes": 65536,
}


@pytest.mark.parametrize(
    "campos",
    [
        {"presence_timeout_seconds": 39},  # solo presencia; heartbeat 20 viene de BD
        {"presence_timeout_seconds": 10},
        {"heartbeat_seconds": 60, "presence_timeout_seconds": 119},  # ambos enviados
        {"heartbeat_seconds": 30, "presence_timeout_seconds": 59},
    ],
)
async def test_invariante_cruzado_rechaza_presencia_menor_que_dos_latidos(campos):
    pool = _Pool(dict(FILA))
    with pytest.raises(ValueError, match="al menos el doble"):
        await update_settings(pool, **campos)
    assert pool.executed == []  # nada se persistió


async def test_invariante_cruzado_con_solo_el_latido_y_la_presencia_de_bd():
    # presencia 900 viene de BD: latido 60 -> 120 <= 900 bien; pero con presencia 100 no.
    pool = _Pool({**FILA, "presence_timeout_seconds": 100})
    with pytest.raises(ValueError, match="al menos el doble"):
        await update_settings(pool, heartbeat_seconds=60)
    assert pool.executed == []
    pool = _Pool({**FILA, "presence_timeout_seconds": 100})
    await update_settings(
        pool, heartbeat_seconds=50
    )  # 100 == 2 * 50: justo en el límite
    assert pool.executed[0][1] == (50,)


@pytest.mark.parametrize(
    "campos",
    [
        {"presence_timeout_seconds": 40},  # justo el doble de 20
        {"presence_timeout_seconds": 900, "heartbeat_seconds": 60},
        {"heartbeat_seconds": 60},  # 120 <= 900 (BD)
        {"heartbeat_seconds": 1, "presence_timeout_seconds": 2},
        {"msg_expiry_seconds": 60},  # no toca los acoplados
    ],
)
async def test_combinaciones_validas_se_persisten(campos):
    pool = _Pool(dict(FILA))
    await update_settings(pool, **campos)
    assert pool.executed and pool.executed[0][1] == tuple(campos.values())


async def test_estado_heredado_invalido_no_bloquea_campos_no_relacionados():
    pool = _Pool({**FILA, "presence_timeout_seconds": 10, "heartbeat_seconds": 20})
    await update_settings(pool, max_body_bytes=100)
    assert pool.executed[0][1] == (100,)


async def test_sin_fila_usa_los_defaults_para_el_invariante():
    pool = _Pool(None)  # defaults de config: heartbeat 20
    with pytest.raises(ValueError, match="al menos el doble"):
        await update_settings(pool, presence_timeout_seconds=39)
    await update_settings(pool, presence_timeout_seconds=40)


async def test_la_lectura_del_estado_actual_bloquea_la_fila():
    # El FOR UPDATE serializa PUT concurrentes: cada uno valida sobre el anterior.
    consultas = []

    class ConnEspia(_Conn):
        async def fetchrow(self, sql, *args):
            consultas.append(sql)
            return await super().fetchrow(sql, *args)

    class PoolEspia(_Pool):
        def acquire(self):
            pool = self

            class _A:
                async def __aenter__(self):
                    return ConnEspia(pool)

                async def __aexit__(self, *a):
                    return False

            return _A()

    await update_settings(PoolEspia(dict(FILA)), heartbeat_seconds=5)
    assert any("FOR UPDATE" in c for c in consultas)
