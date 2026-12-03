"""Tests for curator_catalog service (Task 2).

TDD — these tests are written BEFORE the implementation.
They cover:
- _sanitize helper (pure, no file I/O) for unit isolation
- validate_params: drops unknown keys, clamps out-of-range, coerces type
- provider_schema: unknown provider returns None
- load_catalog: reads the real YAML from the repo (absolute path)

For tests that call validate_params / provider_schema we fix
settings.CURATOR_PROVIDERS_FILE to an absolute path and clear
load_catalog's lru_cache between cases so each test is independent.
"""

from pathlib import Path

import pytest

# Absolute path to the real YAML inside the repo so tests do not depend on CWD.
# This file lives at llmwiki/tests/; parent.parent is llmwiki/.
_REPO_ROOT = Path(__file__).parent.parent
_REAL_YAML = str(_REPO_ROOT / "config" / "curator" / "providers.yaml")


@pytest.fixture(autouse=True)
def _fix_yaml_path_and_clear_cache(monkeypatch):
    """Point settings.CURATOR_PROVIDERS_FILE at the real YAML and flush cache."""
    from config import settings

    monkeypatch.setattr(settings, "CURATOR_PROVIDERS_FILE", _REAL_YAML)

    # Clear the lru_cache on the module function (imported lazily to let the
    # fixture run first on the initial import when the module doesn't exist yet).
    try:
        from services.curator_catalog import load_catalog

        load_catalog.cache_clear()
    except ImportError:
        pass

    yield

    # Clear again after the test to avoid leaking state.
    try:
        from services.curator_catalog import load_catalog

        load_catalog.cache_clear()
    except ImportError:
        pass


# ---------------------------------------------------------------------------
# _sanitize — pure helper (no I/O, no YAML file needed)
# ---------------------------------------------------------------------------


def test_sanitize_drops_unknown_key():
    """Keys absent from param_specs must be discarded silently."""
    from services.curator_catalog import _sanitize

    specs = [{"name": "temperature", "type": "float", "min": 0.0, "max": 2.0}]
    result = _sanitize(specs, {"temperature": 0.5, "evil_key": 99})
    assert "evil_key" not in result
    assert result["temperature"] == pytest.approx(0.5)


def test_sanitize_clamps_above_max():
    """Values above max must be clamped to max."""
    from services.curator_catalog import _sanitize

    specs = [{"name": "temperature", "type": "float", "min": 0.0, "max": 1.0}]
    result = _sanitize(specs, {"temperature": 1.5})
    assert result["temperature"] == pytest.approx(1.0)


def test_sanitize_clamps_below_min():
    """Values below min must be clamped to min."""
    from services.curator_catalog import _sanitize

    specs = [{"name": "top_k", "type": "int", "min": 0, "max": 100}]
    result = _sanitize(specs, {"top_k": -5})
    assert result["top_k"] == 0


def test_sanitize_coerces_string_to_int():
    """String '2048' must be coerced to int 2048."""
    from services.curator_catalog import _sanitize

    specs = [{"name": "max_tokens", "type": "int", "min": 1, "max": 16384}]
    result = _sanitize(specs, {"max_tokens": "2048"})
    assert result["max_tokens"] == 2048
    assert isinstance(result["max_tokens"], int)


def test_sanitize_coerces_string_to_float():
    """String '0.7' must be coerced to float."""
    from services.curator_catalog import _sanitize

    specs = [{"name": "temperature", "type": "float", "min": 0.0, "max": 2.0}]
    result = _sanitize(specs, {"temperature": "0.7"})
    assert result["temperature"] == pytest.approx(0.7)
    assert isinstance(result["temperature"], float)


def test_sanitize_raises_value_error_on_non_coercible():
    """'abc' cannot be coerced to int — must raise ValueError."""
    from services.curator_catalog import _sanitize

    specs = [{"name": "max_tokens", "type": "int", "min": 1, "max": 16384}]
    with pytest.raises(ValueError):
        _sanitize(specs, {"max_tokens": "abc"})


def test_sanitize_accepts_int_for_float_param():
    """An integer value for a float param should be accepted and converted."""
    from services.curator_catalog import _sanitize

    specs = [{"name": "temperature", "type": "float", "min": 0.0, "max": 2.0}]
    result = _sanitize(specs, {"temperature": 1})
    assert isinstance(result["temperature"], float)


# ---------------------------------------------------------------------------
# validate_params — depends on YAML (uses real providers.yaml)
# ---------------------------------------------------------------------------


def test_validate_params_drops_unknown_keys():
    """validate_params must drop keys not in the provider's schema."""
    from services.curator_catalog import validate_params

    out = validate_params("openai", {"temperature": 0.3, "evil": 1})
    assert "evil" not in out
    assert out["temperature"] == pytest.approx(0.3)


def test_validate_params_clamps_out_of_range_anthropic():
    """anthropic temperature max is 1.0; 1.5 must be clamped to 1.0."""
    from services.curator_catalog import validate_params

    out = validate_params("anthropic", {"temperature": 1.5})
    assert out["temperature"] == pytest.approx(1.0)


def test_validate_params_coerces_string_int():
    """'2048' string must be coerced to int 2048 for openai max_tokens."""
    from services.curator_catalog import validate_params

    result = validate_params("openai", {"max_tokens": "2048"})
    assert result["max_tokens"] == 2048


def test_validate_params_raises_on_non_coercible():
    """'abc' for max_tokens must propagate as ValueError."""
    from services.curator_catalog import validate_params

    with pytest.raises(ValueError):
        validate_params("openai", {"max_tokens": "abc"})


def test_validate_params_empty_dict_returns_empty():
    """Empty params in, empty params out (no crash)."""
    from services.curator_catalog import validate_params

    assert validate_params("openai", {}) == {}


# ---------------------------------------------------------------------------
# provider_schema
# ---------------------------------------------------------------------------


def test_provider_schema_unknown_returns_none():
    """An unrecognized provider key must return None, not raise."""
    from services.curator_catalog import provider_schema

    assert provider_schema("nope") is None


def test_provider_schema_known_returns_dict():
    """Known provider must return a dict with at least 'params' key."""
    from services.curator_catalog import provider_schema

    schema = provider_schema("ollama")
    assert schema is not None
    assert "params" in schema
    assert isinstance(schema["params"], list)


def test_provider_schema_anthropic_has_auth_x_api_key():
    """anthropic auth mode must be 'x-api-key'."""
    from services.curator_catalog import provider_schema

    schema = provider_schema("anthropic")
    assert schema is not None
    assert schema["auth"]["mode"] == "x-api-key"
    assert "anthropic-version" in schema["auth"].get("extra_headers", {})


# ---------------------------------------------------------------------------
# load_catalog
# ---------------------------------------------------------------------------


def test_load_catalog_has_providers_key():
    """load_catalog() must return a dict with a 'providers' key."""
    from services.curator_catalog import load_catalog

    catalog = load_catalog()
    assert "providers" in catalog


def test_load_catalog_contains_three_providers():
    """The catalog must declare exactly the three expected providers."""
    from services.curator_catalog import load_catalog

    providers = load_catalog()["providers"]
    assert set(providers.keys()) == {"ollama", "openai", "anthropic"}


def test_load_catalog_is_cached():
    """Calling load_catalog twice must return the same object (lru_cache)."""
    from services.curator_catalog import load_catalog

    load_catalog.cache_clear()
    first = load_catalog()
    second = load_catalog()
    assert first is second
