"""Curator provider catalog — loads and validates providers.yaml.

This module is API-only. It must NOT be imported from mcp/.

Public interface:
    load_catalog()           -> dict   (cached, key: 'providers')
    provider_schema(name)    -> dict | None
    validate_params(name, p) -> dict   (sanitized; raises ValueError on bad coercion)

Internal helper:
    _sanitize(specs, params) -> dict   (pure, no I/O — extracted for unit testing)
"""

from __future__ import annotations

import functools
from typing import Any

import yaml

from config import settings


@functools.lru_cache(maxsize=1)
def load_catalog() -> dict:
    """Parse providers.yaml and return the full catalog dict.

    Cached for the lifetime of the process — the YAML changes only on redeploy.
    Call load_catalog.cache_clear() in tests to reset between cases.

    Do not mutate the returned dict; it is the cached reference.
    """
    with open(settings.CURATOR_PROVIDERS_FILE, encoding="utf-8") as f:
        return yaml.safe_load(f)


def provider_schema(provider: str) -> dict | None:
    """Return the schema block for a provider, or None if unknown."""
    return load_catalog().get("providers", {}).get(provider)


def validate_params(provider: str, params: dict) -> dict:
    """Return a sanitized copy of params for the given provider.

    - Drops keys absent from the provider's param schema.
    - Coerces each value to the declared type (int/float).
    - Clamps each value to [min, max].
    - Raises ValueError if a value is not coercible to its declared type.

    If the provider is unknown, returns {} without raising; callers that need to
    reject an unknown provider must check provider_schema() separately.
    """
    schema = provider_schema(provider)
    if schema is None:
        # Unknown provider — return empty to avoid persisting arbitrary data.
        return {}
    return _sanitize(schema.get("params", []), params)


def _sanitize(param_specs: list[dict], params: dict[str, Any]) -> dict:
    """Pure sanitization helper — no file I/O, no settings dependency.

    param_specs: list of param descriptors from the YAML
                 (each has: name, type, min, max)
    params:      raw input dict from the caller

    Returns a new dict with only valid, coerced, clamped values.
    Raises ValueError when a value is not coercible to its declared type.
    """
    spec_by_name = {s["name"]: s for s in param_specs}
    result: dict[str, Any] = {}

    for key, raw_value in params.items():
        spec = spec_by_name.get(key)
        if spec is None:
            # Key not in schema — silently discard (hostile input protection).
            continue

        type_name: str = spec["type"]
        # Coerce to declared type. int coercion goes via float to handle "2048.0".
        try:
            if type_name == "int":
                value: int | float = int(float(raw_value))
            elif type_name == "float":
                value = float(raw_value)
            else:
                # Unknown type declaration — skip clamp (no numeric coercion) and
                # pass through as-is. Dead code with the current YAML (int/float only).
                result[key] = raw_value
                continue
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Parameter '{key}' cannot be coerced to {type_name}: {raw_value!r}"
            ) from exc

        # Clamp to [min, max] when both bounds are present.
        low = spec.get("min")
        high = spec.get("max")
        if low is not None:
            value = max(type(value)(low), value)
        if high is not None:
            value = min(type(value)(high), value)

        result[key] = value

    return result
