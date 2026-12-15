"""Tests puros de api/services/broker/messages.py (sin BD)."""

import uuid

import pytest
from services.broker.messages import _as_uuid, _validate_body


@pytest.mark.parametrize("body", [None, "", "  \n", 5])
def test_body_invalido(body):
    with pytest.raises(ValueError):
        _validate_body(body, 100)


def test_body_limite_en_bytes_utf8():
    assert _validate_body("a" * 10, 10)
    with pytest.raises(ValueError):
        _validate_body("a" * 11, 10)
    # 4 caracteres pero 8 bytes en UTF-8: el límite es en bytes, no en caracteres.
    with pytest.raises(ValueError):
        _validate_body("ñññ" + "ñ", 7)
    assert _validate_body("ñññ", 6)


def test_as_uuid():
    u = uuid.uuid4()
    assert _as_uuid(u, "x") == u
    assert _as_uuid(str(u), "x") == u
    for malo in ("no-uuid", None, 5, "1; DROP TABLE x"):
        with pytest.raises(ValueError):
            _as_uuid(malo, "x")
