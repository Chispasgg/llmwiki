"""Tests for curator/context.py — related_pages function.

Unit tests: fake VaultFS (AsyncMock of search_chunks) — no live Postgres required.
"""

from unittest.mock import ANY, AsyncMock

from curator.context import related_pages


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_chunk(path: str, title: str, score: float = 1.0) -> dict:
    """Minimal chunk dict matching the shape returned by search_chunks."""
    return {
        "content": f"Content of {title}.",
        "page": 1,
        "header_breadcrumb": None,
        "chunk_index": 0,
        "filename": path.lstrip("/").replace("/", "_") + ".md",
        "title": title,
        "path": path,
        "file_type": "md",
        "tags": [],
        "score": score,
    }


_DOC = {
    "title": "My Document",
    "content": "This is the original content of my document.",
    "path": "/wiki/my-doc",
}

_KB_ID = "kb-aaaaaaaa"


def _make_fs(chunks: list[dict]) -> AsyncMock:
    """Return a fake VaultFS whose search_chunks returns the given chunks."""
    fs = AsyncMock()
    fs.search_chunks = AsyncMock(return_value=chunks)
    return fs


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_related_pages_returns_topk():
    """Returns at most `limit` unique documents from search results."""
    chunks = [_make_chunk(f"/wiki/doc-{i}", f"Doc {i}") for i in range(10)]
    fs = _make_fs(chunks)

    result = await related_pages(fs, _KB_ID, _DOC, limit=5)

    assert len(result) == 5
    fs.search_chunks.assert_called_once_with(_KB_ID, ANY, 15)


async def test_related_pages_excludes_self():
    """The input document's own path is excluded even when its chunk ranks first."""
    self_chunk = _make_chunk("/wiki/my-doc", "My Document", score=0.99)
    other_chunks = [_make_chunk(f"/wiki/doc-{i}", f"Doc {i}") for i in range(5)]
    fs = _make_fs([self_chunk] + other_chunks)

    result = await related_pages(fs, _KB_ID, _DOC, limit=5)

    paths = [r["path"] for r in result]
    assert "/wiki/my-doc" not in paths
    assert len(result) == 5


async def test_related_pages_tolerates_null_embeddings_via_lexical():
    """When embeddings are NULL, search_chunks falls back to lexical internally.

    We simulate this: search_chunks returns lexical-style results (ts_rank scores).
    related_pages must return them without error even when fewer than limit.
    """
    # Only 3 docs available (simulates sparse KB or all embeddings deferred).
    lexical_chunks = [
        _make_chunk(f"/wiki/lex-{i}", f"Lex Doc {i}", score=0.5 - i * 0.1)
        for i in range(3)
    ]
    fs = _make_fs(lexical_chunks)

    result = await related_pages(fs, _KB_ID, _DOC, limit=5)

    # Fewer results than limit is acceptable — no error raised.
    assert len(result) == 3
    assert all(r["path"].startswith("/wiki/lex-") for r in result)


async def test_related_pages_empty_ok():
    """Returns [] without error when search_chunks finds nothing."""
    fs = _make_fs([])

    result = await related_pages(fs, _KB_ID, _DOC, limit=5)

    assert result == []
