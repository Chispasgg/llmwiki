"""Parseo tolerante de la respuesta del LLM del curador.

El LLM puede devolver el JSON envuelto en un bloque ```json ... ``` o con texto
alrededor. Esta función lo extrae y valida los campos obligatorios antes de
construir un CurationProposal.

Nunca lanza excepción: devuelve None y registra un warning si el texto no
contiene JSON válido o faltan campos obligatorios.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Categorías admitidas. Si el LLM devuelve otra cosa, se usa el valor por defecto.
_VALID_CATEGORIES = frozenset(
    {"normalize", "dedup", "crosslink", "contradiction", "merge"}
)
_DEFAULT_CATEGORY = "normalize"

# Regex para bloque delimitado por ```json ... ```
_FENCED_JSON_RE = re.compile(r"```json\s*(.*?)\s*```", re.DOTALL)


@dataclass
class CurationProposal:
    """Propuesta de curación validada generada a partir de la respuesta del LLM."""

    proposed_content: str
    hunks: list[dict]
    rationale: str
    category: str


def _extract_json_text(text: str) -> str | None:
    """Extrae el primer bloque JSON encontrado en el texto.

    Estrategia en orden:
    1. Bloque delimitado por ```json ... ```
    2. JSON completo suelto (el texto completo parseado directamente)
    3. Primera aparición de {...} con re.DOTALL
    """
    # 1. Bloque fenced
    m = _FENCED_JSON_RE.search(text)
    if m:
        return m.group(1)

    # 2. Texto completo
    stripped = text.strip()
    if stripped.startswith("{"):
        return stripped

    # 3. Primera aparición de { ... }
    m2 = re.search(r"\{.*\}", text, re.DOTALL)
    if m2:
        return m2.group(0)

    return None


def parse_curation_response(text: str) -> CurationProposal | None:
    """Parsea la respuesta del LLM y devuelve una CurationProposal validada.

    Devuelve None y registra un warning si:
    - el texto no contiene ningún JSON válido
    - faltan `proposed_content` (str no vacío), `hunks` (list) o `rationale` (str)
    """
    json_text = _extract_json_text(text)
    if json_text is None:
        logger.warning(
            "parse_curation_response: no se encontró bloque JSON en la respuesta"
        )
        return None

    try:
        data = json.loads(json_text)
    except json.JSONDecodeError as exc:
        logger.warning("parse_curation_response: JSON inválido — %s", exc)
        return None

    if not isinstance(data, dict):
        logger.warning("parse_curation_response: el JSON raíz no es un objeto")
        return None

    # Validar proposed_content
    proposed_content = data.get("proposed_content")
    if not isinstance(proposed_content, str) or not proposed_content.strip():
        logger.warning("parse_curation_response: 'proposed_content' ausente o vacío")
        return None

    # Validar hunks
    hunks = data.get("hunks")
    if not isinstance(hunks, list):
        logger.warning("parse_curation_response: 'hunks' ausente o no es lista")
        return None

    # Validar rationale
    rationale = data.get("rationale")
    if not isinstance(rationale, str):
        logger.warning("parse_curation_response: 'rationale' ausente o no es str")
        return None

    # Validar category — tolerante: categoria desconocida cae al default
    raw_category = data.get("category", "")
    category = (
        raw_category
        if isinstance(raw_category, str) and raw_category in _VALID_CATEGORIES
        else _DEFAULT_CATEGORY
    )
    if category != raw_category:
        logger.warning(
            "parse_curation_response: category %r no reconocida; usando %r",
            raw_category,
            _DEFAULT_CATEGORY,
        )

    return CurationProposal(
        proposed_content=proposed_content,
        hunks=hunks,
        rationale=rationale,
        category=category,
    )
