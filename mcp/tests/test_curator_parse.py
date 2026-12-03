"""Tests para curator/parse.py — parseo tolerante de la respuesta del LLM del curador.

Los tests validan:
- JSON plano válido (todos los campos presentes y correctos)
- JSON envuelto en bloque ```json ... ``` (con texto antes y después)
- Respuesta malformada (no contiene JSON válido) → None
- JSON válido pero sin `proposed_content` → None
- JSON válido pero `hunks` no es lista → None
- JSON raíz array (no objeto) → None
- `rationale` no es str → None
- Prosa con llaves inválidas/objetos previos antes del JSON real → parsea el bueno
- JSON seguido de texto extra → parsea el JSON (no falla por extra data)
"""

import json

from curator.parse import CurationProposal, parse_curation_response

# ---------------------------------------------------------------------------
# Fixtures: payloads JSON válidos
# ---------------------------------------------------------------------------

VALID_PAYLOAD: dict = {
    "proposed_content": "# Título\n\nContenido propuesto.",
    "hunks": [{"old": "texto viejo", "new": "texto nuevo"}],
    "rationale": "El contenido tenía duplicados.",
    "category": "dedup",
}


# ---------------------------------------------------------------------------
# test_parse_valid: JSON plano sin envoltorio
# ---------------------------------------------------------------------------


def test_parse_valid():
    """Un JSON limpio con todos los campos debe devolver un CurationProposal correcto."""
    text = json.dumps(VALID_PAYLOAD)
    result = parse_curation_response(text)

    assert result is not None
    assert isinstance(result, CurationProposal)
    assert result.proposed_content == VALID_PAYLOAD["proposed_content"]
    assert result.hunks == VALID_PAYLOAD["hunks"]
    assert result.rationale == VALID_PAYLOAD["rationale"]
    assert result.category == VALID_PAYLOAD["category"]


# ---------------------------------------------------------------------------
# test_parse_valid_fenced_json: JSON dentro de ```json ... ```
# ---------------------------------------------------------------------------


def test_parse_valid_fenced_json():
    """Un JSON envuelto en bloque ```json``` (con texto antes y después) debe parsearse."""
    text = (
        "Aquí va mi propuesta de curación:\n\n"
        "```json\n" + json.dumps(VALID_PAYLOAD) + "\n```\n\n"
        "Por favor revisa los cambios."
    )
    result = parse_curation_response(text)

    assert result is not None
    assert result.proposed_content == VALID_PAYLOAD["proposed_content"]
    assert result.category == "dedup"


# ---------------------------------------------------------------------------
# test_parse_malformed_returns_none: texto sin JSON válido
# ---------------------------------------------------------------------------


def test_parse_malformed_returns_none():
    """Texto sin ningún JSON válido debe devolver None sin lanzar excepción."""
    result = parse_curation_response("No hay ningún JSON aquí, solo texto libre.")
    assert result is None


# ---------------------------------------------------------------------------
# test_parse_missing_proposed_content_returns_none: falta proposed_content
# ---------------------------------------------------------------------------


def test_parse_missing_proposed_content_returns_none():
    """JSON sin `proposed_content` debe devolver None."""
    payload = {
        "hunks": [],
        "rationale": "sin rationale relevante",
        "category": "normalize",
    }
    result = parse_curation_response(json.dumps(payload))
    assert result is None


# ---------------------------------------------------------------------------
# test_parse_hunks_not_list_returns_none: hunks no es lista
# ---------------------------------------------------------------------------


def test_parse_hunks_not_list_returns_none():
    """JSON con `hunks` que no es lista debe devolver None."""
    payload = {
        "proposed_content": "Contenido válido.",
        "hunks": "esto no es una lista",
        "rationale": "alguna razón",
        "category": "contradiction",
    }
    result = parse_curation_response(json.dumps(payload))
    assert result is None


# ---------------------------------------------------------------------------
# test_parse_root_array_returns_none: JSON raíz es array, no objeto
# ---------------------------------------------------------------------------


def test_parse_root_array_returns_none():
    """Un bloque ```json``` que contiene un array (no objeto) debe devolver None."""
    text = "```json\n[1, 2, 3]\n```"
    result = parse_curation_response(text)
    assert result is None


# ---------------------------------------------------------------------------
# test_parse_rationale_not_str_returns_none: rationale no es str
# ---------------------------------------------------------------------------


def test_parse_rationale_not_str_returns_none():
    """JSON con `rationale` de tipo no-str (ej. int) debe devolver None."""
    payload = {
        "proposed_content": "Contenido válido.",
        "hunks": [],
        "rationale": 42,
        "category": "normalize",
    }
    result = parse_curation_response(json.dumps(payload))
    assert result is None


# ---------------------------------------------------------------------------
# test_parse_prose_before_json: objeto JSON inválido/sin-campos antes del real
#
# El LLM puede incluir un objeto parcial o de metadatos ANTES del JSON real.
# El parser debe saltar los objetos que no satisfacen los campos obligatorios
# y usar el primero que sí los satisface.
# ---------------------------------------------------------------------------


def test_parse_prose_before_json():
    """Prosa con un objeto JSON sin los campos requeridos antes del JSON correcto."""
    preamble_obj = json.dumps({"debug": True, "version": 1})
    real_obj = json.dumps(VALID_PAYLOAD)
    # Texto: un objeto válido-pero-sin-campos, luego texto, luego el JSON correcto.
    text = f"Metadatos: {preamble_obj}\n\nAquí la propuesta: {real_obj}"
    result = parse_curation_response(text)

    assert result is not None
    assert result.proposed_content == VALID_PAYLOAD["proposed_content"]


# ---------------------------------------------------------------------------
# test_parse_json_with_trailing_text: JSON seguido de texto libre
#
# Si el LLM añade notas después del JSON, json.loads falla con "extra data".
# El parser debe igualmente extraer y usar el objeto JSON.
# ---------------------------------------------------------------------------


def test_parse_json_with_trailing_text():
    """JSON correcto seguido de texto extra debe parsearse igualmente."""
    real_obj = json.dumps(VALID_PAYLOAD)
    text = f"{real_obj}\n\nFin del mensaje. Por favor revisa."
    result = parse_curation_response(text)

    assert result is not None
    assert result.proposed_content == VALID_PAYLOAD["proposed_content"]
