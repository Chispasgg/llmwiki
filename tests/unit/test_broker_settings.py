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


class _Pool:
    def __init__(self):
        self.executed = []

    async def execute(self, sql, *args):
        self.executed.append((sql, args))

    async def fetchrow(self, sql, *args):
        return None


@pytest.mark.parametrize(
    "campos",
    [
        {"msg_expiry_seconds": 0},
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
