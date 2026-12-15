"""Settings efectivos del broker: defaults de config.py sobre la fila singleton de BD.

Solo los cinco valores editables en caliente viven en broker_settings;
BROKER_SWEEP_INTERVAL_SECONDS es de arranque y se lee directamente de config.
"""

from dataclasses import dataclass, fields

from config import settings as app_settings

# Rango válido (mín, máx) por campo. Es también la lista blanca de columnas
# que update_settings puede tocar: nunca se interpola entrada del llamador en el SQL.
_RANGES: dict[str, tuple[int, int]] = {
    "msg_expiry_seconds": (1, 7 * 24 * 3600),
    "channel_cleanup_seconds": (1, 30 * 24 * 3600),
    "presence_timeout_seconds": (1, 24 * 3600),
    "heartbeat_seconds": (1, 300),
    "max_body_bytes": (1, 10 * 1024 * 1024),
}


@dataclass(frozen=True)
class BrokerSettings:
    msg_expiry_seconds: int
    channel_cleanup_seconds: int
    presence_timeout_seconds: int
    heartbeat_seconds: int
    max_body_bytes: int


_COLUMNS = ", ".join(f.name for f in fields(BrokerSettings))


def effective_settings(row: dict | None) -> BrokerSettings:
    """Valor efectivo: la fila de BD si existe; si no, los defaults de config."""
    if row is None:
        return BrokerSettings(
            msg_expiry_seconds=app_settings.BROKER_MSG_EXPIRY_SECONDS,
            channel_cleanup_seconds=app_settings.BROKER_CHANNEL_CLEANUP_SECONDS,
            presence_timeout_seconds=app_settings.BROKER_PRESENCE_TIMEOUT_SECONDS,
            heartbeat_seconds=app_settings.BROKER_HEARTBEAT_SECONDS,
            max_body_bytes=app_settings.BROKER_MAX_BODY_BYTES,
        )
    return BrokerSettings(**{name: row[name] for name in _RANGES})


async def get_settings(pool) -> BrokerSettings:
    row = await pool.fetchrow(
        f"SELECT {_COLUMNS} FROM broker_settings WHERE id = 1"  # noqa: S608 (columnas fijas)
    )
    return effective_settings(dict(row) if row else None)


async def update_settings(pool, **campos: int) -> BrokerSettings:
    """UPDATE parcial de los campos indicados; ValueError si alguno es inválido."""
    for name, value in campos.items():
        if name not in _RANGES:
            raise ValueError(f"Campo desconocido: {name}")
        low, high = _RANGES[name]
        # bool es subclase de int: se rechaza explícitamente.
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} debe ser un entero")
        if not low <= value <= high:
            raise ValueError(f"{name} debe estar entre {low} y {high}")

    if campos:
        set_parts = [f"{name} = ${i}" for i, name in enumerate(campos, start=1)]
        set_parts.append("updated_at = now()")
        await pool.execute(
            f"UPDATE broker_settings SET {', '.join(set_parts)} WHERE id = 1",  # noqa: S608 (nombres de lista blanca)
            *campos.values(),
        )
    return await get_settings(pool)
