"""Settings efectivos del broker: defaults de config.py sobre la fila singleton de BD.

Solo los cinco valores editables en caliente viven en broker_settings;
BROKER_SWEEP_INTERVAL_SECONDS es de arranque y se lee directamente de config.
"""

from dataclasses import dataclass, fields, replace

from config import settings as app_settings

# Invariantes de validación (cotas de cordura), NO configuración operativa: los valores
# efectivos salen de config.py y de la fila de BD; esto solo acota lo que un superadmin
# puede escribir. Es también la lista blanca de columnas que update_settings puede
# tocar: nunca se interpola entrada del llamador en el SQL.
#
# Acoplamiento: el máximo de `heartbeat_seconds` (60) queda por debajo del
# `stream_timeout` por defecto del puente (90 s): con un latido mayor el puente daría
# la conexión por muerta y reconectaría en bucle.
_RANGES: dict[str, tuple[int, int]] = {
    "msg_expiry_seconds": (1, 7 * 24 * 3600),
    "channel_cleanup_seconds": (1, 30 * 24 * 3600),
    "presence_timeout_seconds": (1, 24 * 3600),
    "heartbeat_seconds": (1, 60),
    "max_body_bytes": (1, 10 * 1024 * 1024),
}

# Un agente que escucha refresca su presencia en cada latido: con un plazo de presencia
# menor que dos latidos quedaría «ausente» entre refrescos (enviar le fallaría y no
# aparecería en la lista de canales).
_PRESENCE_MIN_HEARTBEATS = 2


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


def _validar_invariante(efectivo: BrokerSettings) -> None:
    minimo = _PRESENCE_MIN_HEARTBEATS * efectivo.heartbeat_seconds
    if efectivo.presence_timeout_seconds < minimo:
        raise ValueError(
            "presence_timeout_seconds debe ser al menos el doble de "
            f"heartbeat_seconds ({efectivo.presence_timeout_seconds} < {minimo})"
        )


async def update_settings(pool, **campos: int) -> BrokerSettings:
    """UPDATE parcial de los campos indicados; ValueError si alguno es inválido.

    Además de los rangos por campo, valida el invariante cruzado sobre el estado
    EFECTIVO resultante (valores actuales con los enviados superpuestos), no solo
    sobre lo enviado: enviar uno de los dos campos acoplados no puede romperlo.
    """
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
        async with pool.acquire() as conn:
            async with conn.transaction():
                # FOR UPDATE: dos PUT concurrentes validan y escriben uno tras otro,
                # así que cada uno ve el resultado del anterior.
                row = await conn.fetchrow(
                    f"SELECT {_COLUMNS} FROM broker_settings WHERE id = 1 FOR UPDATE"  # noqa: S608
                )
                actual = effective_settings(dict(row) if row else None)
                # Solo si se toca alguno de los dos acoplados: un estado heredado
                # inválido no debe bloquear la edición de campos no relacionados.
                if (
                    "presence_timeout_seconds" in campos
                    or "heartbeat_seconds" in campos
                ):
                    _validar_invariante(replace(actual, **campos))
                set_parts = [f"{name} = ${i}" for i, name in enumerate(campos, start=1)]
                set_parts.append("updated_at = now()")
                await conn.execute(
                    f"UPDATE broker_settings SET {', '.join(set_parts)} WHERE id = 1",  # noqa: S608 (nombres de lista blanca)
                    *campos.values(),
                )
    return await get_settings(pool)
