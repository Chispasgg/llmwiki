"""Canales y agentes del broker: creación, unión con dedup de nombre, salida y presencia.

Las funciones reciben el pool asyncpg como primer argumento. Todas las
consultas son parametrizadas; la entrada se valida antes de tocar la BD.
"""

import unicodedata

from services.broker.settings import get_settings

# Límite de longitud de nombres de canal/agente (validación de entrada, no negocio).
MAX_NAME_LENGTH = 128

# Remitente de los avisos del propio broker. Reservado: ningún agente puede unirse con
# este nombre, así nadie puede suplantar un aviso de sistema. Vive aquí (no en
# messages.py) porque `messages` importa `channels` y evita un ciclo.
BROKER_SYSTEM_SENDER = "sistema"

# Intentos máximos de asignar nombre en `unirse` si otro agente resulta presente.
MAX_JOIN_ATTEMPTS = 5

# Predicado de presencia (reloj por sentencia, no de transacción: dentro de `unirse`
# se espera el bloqueo del canal y now() quedaría obsoleto): dentro del canal, no ha salido y ha escuchado (o se unió)
# hace menos de $N segundos. Se usa con alias `a` sobre broker_agents.
_PRESENT_SQL = (
    "a.left_at IS NULL "
    "AND COALESCE(a.last_listen_at, a.joined_at) > statement_timestamp() - ({timeout} * interval '1 second')"
)


class CanalNoEncontrado(ValueError):
    """El canal indicado no existe (las rutas lo traducen a 404)."""


def _validate_name(value: str | None, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} es obligatorio")
    if len(value) > MAX_NAME_LENGTH:
        raise ValueError(f"{what} no puede superar {MAX_NAME_LENGTH} caracteres")
    # Categorías Unicode "C*": control, formato, sin asignar, etc.
    if any(unicodedata.category(c).startswith("C") for c in value):
        raise ValueError(f"{what} contiene caracteres de control")
    return value


def next_free_name(base: str, taken: set[str]) -> str:
    """`base` si está libre; si no, el primer `base-N` (N >= 2) libre."""
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


async def crear_canal(pool, name: str) -> dict:
    """Get-or-create idempotente (ON CONFLICT evita la carrera entre dos creadores)."""
    name = _validate_name(name, "El nombre del canal")
    row = await pool.fetchrow(
        """
        INSERT INTO broker_channels (name) VALUES ($1)
        ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
        RETURNING id, name
        """,
        name,
    )
    return {"id": row["id"], "name": row["name"]}


async def listar_canales(pool) -> list[dict]:
    """Canales con los nombres de sus agentes presentes."""
    timeout = (await get_settings(pool)).presence_timeout_seconds
    rows = await pool.fetch(
        f"""
        SELECT c.id, c.name,
               COALESCE(
                   array_agg(a.name ORDER BY a.name)
                       FILTER (WHERE a.id IS NOT NULL AND {_PRESENT_SQL.format(timeout="$1::int")}),
                   '{{}}'::text[]
               ) AS agentes
        FROM broker_channels c
        LEFT JOIN broker_agents a ON a.channel_id = c.id
        GROUP BY c.id, c.name
        ORDER BY c.name
        """,  # noqa: S608 (fragmentos SQL fijos, valores parametrizados)
        timeout,
    )
    return [
        {"id": r["id"], "name": r["name"], "agentes": list(r["agentes"])} for r in rows
    ]


async def _presentes(db, channel_id, timeout: int) -> list[str]:
    rows = await db.fetch(
        f"SELECT a.name FROM broker_agents a WHERE a.channel_id = $1 "  # noqa: S608
        f"AND {_PRESENT_SQL.format(timeout='$2::int')} ORDER BY a.name",
        channel_id,
        timeout,
    )
    return [r["name"] for r in rows]


async def agentes_presentes(pool, channel_id) -> list[str]:
    """Nombres de los agentes presentes en un canal (reutilizable por `enviar`)."""
    timeout = (await get_settings(pool)).presence_timeout_seconds
    return await _presentes(pool, channel_id, timeout)


async def unirse(pool, channel_name: str, nombre: str | None) -> str:
    """Une un agente al canal y devuelve el nombre efectivo (con sufijo si hubo colisión)."""
    channel_name = _validate_name(channel_name, "El nombre del canal")
    nombre = _validate_name(nombre, "El nombre del agente")
    if nombre.strip().casefold() == BROKER_SYSTEM_SENDER.casefold():
        raise ValueError(f"El nombre de agente '{BROKER_SYSTEM_SENDER}' está reservado")
    timeout = (await get_settings(pool)).presence_timeout_seconds

    async with pool.acquire() as conn:
        async with conn.transaction():
            # El bloqueo de la fila del canal serializa uniones concurrentes al
            # mismo canal: dos agentes con el mismo nombre no pueden elegir igual.
            channel = await conn.fetchrow(
                "SELECT id FROM broker_channels WHERE name = $1 FOR UPDATE",
                channel_name,
            )
            if channel is None:
                raise CanalNoEncontrado(f"El canal '{channel_name}' no existe")

            taken = set(await _presentes(conn, channel["id"], timeout))
            for _ in range(MAX_JOIN_ATTEMPTS):
                asignado = next_free_name(nombre, taken)
                if len(asignado) > MAX_NAME_LENGTH:
                    raise ValueError(
                        "Nombre demasiado largo para asignar sufijo; usa uno más corto"
                    )
                # Alta o reactivación de un agente salido/expirado (reconexión). El
                # WHERE impide pisar a uno que siga presente (p. ej. con una escucha
                # que llegó tras calcular `taken`): en ese caso no devuelve fila.
                row = await conn.fetchrow(
                    f"""
                    INSERT INTO broker_agents AS a (channel_id, name, joined_at)
                    VALUES ($1, $2, statement_timestamp())
                    ON CONFLICT (channel_id, name) DO UPDATE
                       SET left_at = NULL, joined_at = statement_timestamp(),
                           last_listen_at = NULL, listen_token = NULL
                     WHERE NOT ({_PRESENT_SQL.format(timeout="$3::int")})
                    RETURNING a.name
                    """,  # noqa: S608 (fragmentos SQL fijos, valores parametrizados)
                    channel["id"],
                    asignado,
                    timeout,
                )
                if row is not None:
                    return row["name"]
                taken.add(asignado)
    raise RuntimeError("No se pudo asignar un nombre de agente; reintenta")


async def salir(pool, channel_name: str, nombre: str) -> None:
    """Marca la salida del agente. Idempotente: si no existe, no hace nada."""
    channel_name = _validate_name(channel_name, "El nombre del canal")
    nombre = _validate_name(nombre, "El nombre del agente")
    await pool.execute(
        """
        UPDATE broker_agents a
           SET left_at = COALESCE(a.left_at, now()), listen_token = NULL
          FROM broker_channels c
         WHERE c.id = a.channel_id AND c.name = $1 AND a.name = $2
        """,
        channel_name,
        nombre,
    )


async def comprobar_miembro(pool, channel_name: str, nombre: str) -> None:
    """Falla (CanalNoEncontrado / ValueError) si el canal no existe o el agente no
    es miembro activo. Lo usa la ruta SSE para devolver el error HTTP antes de
    abrir el flujo (después de enviar las cabeceras ya no se puede cambiar el estado)."""
    channel_name = _validate_name(channel_name, "El nombre del canal")
    nombre = _validate_name(nombre, "El nombre del agente")
    channel = await pool.fetchrow(
        "SELECT id FROM broker_channels WHERE name = $1", channel_name
    )
    if channel is None:
        raise CanalNoEncontrado(f"El canal '{channel_name}' no existe")
    row = await pool.fetchrow(
        "SELECT 1 FROM broker_agents WHERE channel_id = $1 AND name = $2 "
        "AND left_at IS NULL",
        channel["id"],
        nombre,
    )
    if row is None:
        raise ValueError(f"El agente '{nombre}' no se ha unido al canal")
