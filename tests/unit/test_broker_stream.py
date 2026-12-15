"""Tests puros de api/services/broker/stream.py (sin BD)."""

import json
import uuid
from datetime import datetime, timezone

from services.broker.stream import HEARTBEAT, format_event


def _msg(**kw):
    base = {
        "id": uuid.uuid4(),
        "canal": "proy",
        "from_agent": "ana",
        "to_agent": "bob",
        "kind": "mensaje",
        "in_reply_to": None,
        "body": "hola\nmundo ñ",
        "created_at": datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc),
    }
    return {**base, **kw}


def test_format_event_estructura():
    m = _msg()
    ev = format_event(m)
    lineas = ev.split("\n")
    assert lineas[0] == f"id: {m['id']}"
    assert lineas[1].startswith("data: ") and ev.endswith("\n\n")
    assert len(lineas) == 4  # id, data, y la línea vacía final (dos \n)
    data = json.loads(lineas[1][len("data: ") :])
    assert data == {
        "id": str(m["id"]),
        "canal": "proy",
        "de": "ana",
        "para": "bob",
        "tipo": "mensaje",
        "en_respuesta_a": None,
        "body": "hola\nmundo ñ",
        "created_at": "2026-12-15T10:00:00+00:00",
    }


def test_format_event_en_respuesta_a():
    r = uuid.uuid4()
    data = json.loads(
        format_event(_msg(in_reply_to=r, kind="acuse")).split("\n")[1][6:]
    )
    assert data["en_respuesta_a"] == str(r) and data["tipo"] == "acuse"


def test_heartbeat_es_comentario_sse():
    assert HEARTBEAT == ": hb\n\n"
