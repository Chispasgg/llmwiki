"""Tests puros de api/services/broker/channels.py (sin BD)."""

import pytest
from services.broker.channels import MAX_NAME_LENGTH, _validate_name, next_free_name


@pytest.mark.parametrize(
    "base,taken,esperado",
    [
        ("a", set(), "a"),
        ("a", {"b"}, "a"),
        ("a", {"a"}, "a-2"),
        ("a", {"a", "a-2"}, "a-3"),
        ("a", {"a", "a-3"}, "a-2"),  # primer hueco, no el máximo + 1
        ("a", {"a-2"}, "a"),  # base libre aunque exista un sufijo
        ("a", {"a", "a-2", "a-3", "a-4"}, "a-5"),
    ],
)
def test_next_free_name(base, taken, esperado):
    assert next_free_name(base, taken) == esperado


@pytest.mark.parametrize(
    "valor", [None, "", "   ", "x" * (MAX_NAME_LENGTH + 1), "a\nb", "a\x00b", 5]
)
def test_validate_name_rechaza(valor):
    with pytest.raises(ValueError):
        _validate_name(valor, "El nombre")


def test_validate_name_acepta():
    assert _validate_name("agente-1 ñ", "El nombre") == "agente-1 ñ"
    assert _validate_name("x" * MAX_NAME_LENGTH, "El nombre")
