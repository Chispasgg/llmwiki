"""Parseo tolerante de la respuesta del LLM del curador.

El LLM puede devolver el JSON envuelto en un bloque ```json ... ```, con texto
antes o después, o con objetos JSON parciales previos. Este módulo prueba
múltiples candidatos en orden de prioridad y usa el primero que sea un objeto
JSON válido con todos los campos obligatorios.

Nunca lanza excepción: devuelve None y registra un warning si ningún candidato
produce una propuesta válida.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Iterator

logger = logging.getLogger(__name__)

# Categorías admitidas. Categoría desconocida/ausente → _DEFAULT_CATEGORY.
_VALID_CATEGORIES = frozenset(
    {"normalize", "dedup", "crosslink", "contradiction", "merge"}
)
_DEFAULT_CATEGORY = "normalize"

# Regex para cada bloque delimitado por ```json ... ``` (non-greedy, puede haber varios).
_FENCED_JSON_RE = re.compile(r"```json\s*(.*?)\s*```", re.DOTALL)


@dataclass
class CurationProposal:
    """Propuesta de curación validada generada a partir de la respuesta del LLM."""

    proposed_content: str
    hunks: list[dict]
    rationale: str
    category: str


def _iter_candidates(text: str) -> Iterator[str]:
    """Genera cadenas candidatas a parsear como JSON, en orden de prioridad.

    Estrategia:
    1. Cada bloque delimitado por ```json ... ``` (en orden de aparición).
    2. El texto completo stripped (cubre el caso JSON limpio sin envoltorio).
    3. Cada objeto ``{...}`` encontrado de izquierda a derecha mediante
       ``JSONDecoder.raw_decode``; avanza la posición tras cada objeto válido,
       por lo que no produce candidatos solapados.
    """
    # 1. Bloques fenced — puede haber varios; se prueban en orden.
    for m in _FENCED_JSON_RE.finditer(text):
        yield m.group(1).strip()

    # 2. Texto completo (cubre JSON plano).
    yield text.strip()

    # 3. Objetos {...} de izquierda a derecha usando raw_decode para encontrar
    #    el límite real del objeto (evita la captura greedy que mezcla objetos).
    decoder = json.JSONDecoder()
    pos = 0
    while pos < len(text):
        idx = text.find("{", pos)
        if idx == -1:
            break
        try:
            _, end = decoder.raw_decode(text, idx)
            yield text[idx:end]
            pos = end  # avanzar tras el objeto encontrado
        except json.JSONDecodeError:
            pos = idx + 1  # ese { no inicia un objeto válido; seguir buscando


def _build_proposal(data: dict) -> CurationProposal | None:
    """Valida los campos de un dict JSON y construye un CurationProposal.

    Invariantes:
    - ``proposed_content`` debe ser str no vacío.
    - ``hunks`` debe ser list (puede ser lista vacía).
    - ``rationale`` debe ser str (acepta cadena vacía; solo valida tipo).
    - ``category`` desconocida o ausente se sustituye por ``'normalize'``
      (tolerante; no rechaza una propuesta correcta por categoría imprecisa).

    Devuelve None si algún campo obligatorio no cumple su tipo/restricción.
    No registra warnings; los emite parse_curation_response al final.
    """
    proposed_content = data.get("proposed_content")
    if not isinstance(proposed_content, str) or not proposed_content.strip():
        return None

    hunks = data.get("hunks")
    if not isinstance(hunks, list):
        return None

    rationale = data.get("rationale")
    if not isinstance(rationale, str):
        return None

    raw_category = data.get("category", "")
    if isinstance(raw_category, str) and raw_category in _VALID_CATEGORIES:
        category = raw_category
    else:
        logger.warning(
            "parse_curation_response: category %r no reconocida; usando %r",
            raw_category,
            _DEFAULT_CATEGORY,
        )
        category = _DEFAULT_CATEGORY

    return CurationProposal(
        proposed_content=proposed_content,
        hunks=hunks,
        rationale=rationale,
        category=category,
    )


def parse_curation_response(text: str) -> CurationProposal | None:
    """Parsea la respuesta del LLM y devuelve la primera CurationProposal válida.

    Prueba candidatos JSON en orden (bloques ```json```, texto completo, objetos
    ``{...}`` de izquierda a derecha). Por cada candidato que sea un dict válido,
    intenta construir una CurationProposal. Devuelve la primera que supera la
    validación de campos.

    Invariantes de validación:
    - ``proposed_content``: str no vacío (obligatorio).
    - ``hunks``: list (puede ser vacía; obligatorio).
    - ``rationale``: str (acepta cadena vacía; solo valida tipo; obligatorio).
    - ``category``: uno de {normalize, dedup, crosslink, contradiction, merge};
      si está ausente o no reconocida, se usa ``'normalize'`` sin rechazar la
      propuesta.

    Devuelve None y registra un warning si ningún candidato produce una
    propuesta válida. Nunca lanza excepción.
    """
    for candidate in _iter_candidates(text):
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue

        if not isinstance(data, dict):
            continue

        proposal = _build_proposal(data)
        if proposal is not None:
            return proposal

    logger.warning(
        "parse_curation_response: no se encontró ninguna propuesta válida en la respuesta"
    )
    return None
