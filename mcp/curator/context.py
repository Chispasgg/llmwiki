"""Recuperación de páginas relacionadas para el curador de coherencia.

Dado un documento cambiado, devuelve hasta `limit` páginas de la misma KB
que son semántica/léxicamente similares, usando la búsqueda híbrida existente
del proyecto. Los embeddings NULL son tolerados: search_chunks cae a léxico
automáticamente en ese caso.
"""

from __future__ import annotations

_QUERY_CONTENT_CHARS = 200  # Extracto máximo del contenido para construir la query


def _build_query(doc: dict) -> str:
    """Construye la query de búsqueda a partir del título y un extracto del contenido.

    Por qué el extracto y no el contenido completo: la búsqueda FTS/híbrida trabaja
    mejor con términos concisos que con bloques largos de texto.
    """
    title = (doc.get("title") or "").strip()
    content = (doc.get("content") or "").strip()
    excerpt = content[:_QUERY_CONTENT_CHARS]
    return f"{title} {excerpt}".strip()


async def related_pages(
    fs,
    kb_id: str,
    doc: dict,
    limit: int = 5,
) -> list[dict]:
    """Devuelve hasta `limit` páginas de la KB relacionadas con `doc`.

    Args:
        fs:     Instancia de VaultFS (search_chunks debe estar disponible).
        kb_id:  ID de la knowledge base donde buscar.
        doc:    Documento cambiado; se espera al menos 'title', 'content' y 'path'.
        limit:  Número máximo de páginas a devolver.

    Returns:
        Lista de dicts de chunk (el mejor chunk por documento relacionado),
        ordenada por relevancia descendente. Puede ser vacía si no hay
        resultados o si la query queda vacía.

    Tolerancia:
        - Embeddings NULL (job diferido): search_chunks degrada a léxico internamente;
          esta función no necesita gestionarlo explícitamente.
        - Cero relacionadas: devuelve [] sin lanzar excepción.
    """
    query = _build_query(doc)
    if not query:
        return []

    own_path = doc.get("path")

    # Pedimos más candidatos de los necesarios para absorber duplicados y la
    # auto-exclusión del propio documento.
    candidates = await fs.search_chunks(kb_id, query, limit * 3)

    seen_paths: set[str] = set()
    result: list[dict] = []

    for chunk in candidates:
        path = chunk.get("path")
        if path == own_path:
            # Excluir el propio documento.
            continue
        if path in seen_paths:
            # Deduplicar por documento (conservamos el primer chunk, el de mayor score).
            continue
        seen_paths.add(path)
        result.append(chunk)
        if len(result) >= limit:
            break

    return result
