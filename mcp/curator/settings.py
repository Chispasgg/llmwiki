"""Resolución de la configuración efectiva del curador.

Precedencia (BD manda, env es fallback):
  1. Base de datos: tabla ``curator_settings`` (singleton id=true).
     Columnas: enabled, interval_minutes, provider, model, base_url, api_key, params.
  2. Variables de entorno (solo para campos vacíos en BD):
       enabled:          CURATOR_ENABLED
       interval_minutes: CURATOR_INTERVAL_MINUTES  (si BD <= 0)
       provider:         CURATOR_PROVIDER
       base_url:         CURATOR_API_URL
       model:            CURATOR_MODEL
       api_key:          CURATOR_API_KEY

Contrato de retorno de ``resolve_curator_config``:
  {
    "enabled":          bool,
    "provider":         str,
    "base_url":         str,
    "model":            str,
    "api_key":          str,
    "max_tokens":       int,   # de CURATOR_LLM_MAX_TOKENS (siempre de env)
    "interval_minutes": int,   # > 0 garantizado
    "params":           dict,  # parámetros extra del proveedor (jsonb de BD)
  }

No importa de api/: cumple el aislamiento de módulos del proyecto.
"""

import json
import logging

logger = logging.getLogger(__name__)


async def resolve_curator_config(pool, settings) -> dict:
    """Resuelve la configuración efectiva del curador.

    Lee ``curator_settings`` (fila única ``WHERE id = true``) y cae campo a campo
    a las variables de entorno cuando el valor de BD es None o vacío.
    ``interval_minutes`` debe ser > 0; si no, se usa el default del entorno.

    Args:
        pool:     asyncpg pool (modo hosted).
        settings: objeto Settings con los campos CURATOR_*.

    Returns:
        dict con claves: enabled, provider, base_url, model, api_key,
        max_tokens, interval_minutes, params.
    """
    row = await pool.fetchrow(
        "SELECT enabled, interval_minutes, provider, model, base_url, api_key, params"
        " FROM curator_settings WHERE id = true"
    )

    # --- enabled ----------------------------------------------------------------
    if row is not None and row["enabled"] is not None:
        enabled = bool(row["enabled"])
    else:
        enabled = bool(settings.CURATOR_ENABLED)

    # --- provider ---------------------------------------------------------------
    provider = (row["provider"] if row else "") or ""
    if not provider:
        provider = settings.CURATOR_PROVIDER or ""

    # --- base_url ---------------------------------------------------------------
    base_url = (row["base_url"] if row else "") or ""
    if not base_url:
        base_url = settings.CURATOR_API_URL or ""

    # --- model ------------------------------------------------------------------
    model = (row["model"] if row else "") or ""
    if not model:
        model = settings.CURATOR_MODEL or ""

    # --- api_key ----------------------------------------------------------------
    api_key = (row["api_key"] if row else "") or ""
    if not api_key:
        api_key = settings.CURATOR_API_KEY or ""

    # --- interval_minutes (debe ser > 0) ----------------------------------------
    raw_interval = row["interval_minutes"] if row else None
    if raw_interval is not None and raw_interval > 0:
        interval_minutes = raw_interval
    else:
        interval_minutes = settings.CURATOR_INTERVAL_MINUTES

    # Fail-closed: si tras el fallback el intervalo sigue siendo inválido,
    # mejor fallar ruidoso que programar un scheduler con intervalo 0.
    # El wiring (T-010) capturará este error y dejará el curador deshabilitado.
    if interval_minutes <= 0:
        logger.warning(
            "CURATOR_INTERVAL_MINUTES inválido (%d); debe ser > 0", interval_minutes
        )
        raise ValueError(
            f"CURATOR_INTERVAL_MINUTES inválido: debe ser > 0, se obtuvo {interval_minutes}"
        )

    # --- max_tokens (siempre de env; no es un ajuste del superadmin) ------------
    max_tokens = settings.CURATOR_LLM_MAX_TOKENS

    # --- params (jsonb en BD; asyncpg puede devolver str o None) ---------------
    # Patrón simétrico al helper _decode_params de curation_store (T1).
    raw_params = row["params"] if row else None
    if not raw_params:
        params: dict = {}
    elif isinstance(raw_params, str):
        try:
            params = json.loads(raw_params)
        except json.JSONDecodeError:
            # JSON corrupto en BD (p. ej. escritura truncada): fail-closed, el curador arranca
            logger.warning(
                "params jsonb corrupto en curator_settings; se usa {}. Valor: %r",
                raw_params,
            )
            params = {}
    else:
        # asyncpg puede decodificar jsonb a dict directamente según configuración
        params = raw_params

    return {
        "enabled": enabled,
        "provider": provider,
        "base_url": base_url,
        "model": model,
        "api_key": api_key,
        "max_tokens": max_tokens,
        "interval_minutes": interval_minutes,
        "params": params,
    }
