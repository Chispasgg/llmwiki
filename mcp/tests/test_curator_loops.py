"""Tests for curator/loops.py — run_curation_pass and run_apply_pass.

Unit tests: fake pool/store/llm/fs — no live Postgres required.

Both loops depend on injected collaborators (store, llm, fs_factory), so all
Postgres interaction can be replaced with AsyncMock without patching internals,
except for PostgresVaultFS which is instantiated inside run_curation_pass and
is patched via unittest.mock.patch.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import asyncpg.exceptions
import pytest

from curator.loops import run_apply_pass, run_curation_pass
from curator.store import CuratorProposalStore


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_KB_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_USER_ID = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
_DOC_ID_1 = "cccccccc-cccc-cccc-cccc-cccccccccccc"
_DOC_ID_2 = "dddddddd-dddd-dddd-dddd-dddddddddddd"
_PROPOSAL_ID_1 = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
_PROPOSAL_ID_2 = "ffffffff-ffff-ffff-ffff-ffffffffffff"

_KB_ROW = {"id": _KB_ID, "user_id": _USER_ID, "slug": "test-kb"}

_WATERMARK = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)

# updated_at values strictly after _WATERMARK (simulating docs changed in this window)
_DOC_1_UPDATED_AT = datetime(2026, 12, 1, 1, 0, 0, tzinfo=timezone.utc)
_DOC_2_UPDATED_AT = datetime(2026, 12, 1, 2, 0, 0, tzinfo=timezone.utc)

_DOC_1 = {
    "id": _DOC_ID_1,
    "path": "/wiki/page-1.md",
    "title": "Page 1",
    "content": "Some content about page 1.",
    "version": 3,
    "updated_at": _DOC_1_UPDATED_AT,
}

_DOC_2 = {
    "id": _DOC_ID_2,
    "path": "/wiki/page-2.md",
    "title": "Page 2",
    "content": "Some content about page 2.",
    "version": 7,
    "updated_at": _DOC_2_UPDATED_AT,
}

_CURATOR_CFG = {
    "enabled": True,
    "provider": "ollama",
    "model": "llama3",
    "base_url": "http://localhost:11434",
    "api_key": "",
    "max_tokens": 4096,
    "interval_minutes": 120,
}

_VALID_LLM_RESPONSE = (
    '{"proposed_content": "Improved content", '
    '"hunks": [], "rationale": "Better", "category": "normalize"}'
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_store(
    *,
    watermark=_WATERMARK,
    changed_docs=None,
    has_open: bool = False,
    approved_proposals=None,
):
    """Build a fake CuratorProposalStore-compatible object."""
    store = MagicMock()
    store.get_watermark = AsyncMock(return_value=watermark)
    store.set_watermark = AsyncMock()
    store.docs_changed_since = AsyncMock(
        return_value=changed_docs if changed_docs is not None else []
    )
    store.has_open_proposal = AsyncMock(return_value=has_open)
    store.insert_proposal = AsyncMock(return_value={"id": "new-proposal-id"})
    store.list_approved = AsyncMock(
        return_value=approved_proposals if approved_proposals is not None else []
    )
    return store


def _make_llm(response_text: str = _VALID_LLM_RESPONSE):
    """Build a fake CuratorLLM that returns the given text."""
    llm = MagicMock()
    llm.complete = AsyncMock(return_value=response_text)
    return llm


def _make_fs(apply_result: dict | None = None):
    """Build a fake VaultFS."""
    fs = MagicMock()
    fs.search_chunks = AsyncMock(return_value=[])
    fs.apply_curation = AsyncMock(
        return_value=apply_result
        if apply_result is not None
        else {"ok": True, "status": "applied"}
    )
    return fs


def _make_prompt_dir(tmp_path, base_content: str = "You are a curator."):
    """Create a minimal prompt directory with prompt.base.md."""
    (tmp_path / "prompt.base.md").write_text(base_content)
    return str(tmp_path)


# ---------------------------------------------------------------------------
# Tests — run_curation_pass (T-008)
# ---------------------------------------------------------------------------


async def test_pass_creates_pending_for_changed_doc(tmp_path):
    """Creates one proposal for a changed doc when no open proposal exists."""
    prompt_dir = _make_prompt_dir(tmp_path)
    store = _make_store(watermark=_WATERMARK, changed_docs=[_DOC_1])
    llm = _make_llm()

    with patch("curator.loops.PostgresVaultFS") as mock_fs_cls:
        mock_fs_cls.return_value = _make_fs()
        count = await run_curation_pass(
            pool=None,
            kb_row=_KB_ROW,
            store=store,
            llm=llm,
            prompt_dir=prompt_dir,
            settings=_CURATOR_CFG,
        )

    assert count == 1
    store.insert_proposal.assert_called_once()
    kw = store.insert_proposal.call_args.kwargs
    assert kw["document_id"] == _DOC_ID_1
    assert kw["kb_id"] == _KB_ID
    assert kw["base_version"] == 3
    assert kw["provider"] == "ollama"
    assert kw["model"] == "llama3"
    assert kw["proposed_content"] == "Improved content"
    # Watermark must always be advanced at the end of the pass.
    store.set_watermark.assert_called_once()


async def test_pass_cutoff_captured_before_docs_fetch(tmp_path):
    """docs_changed_since is called with an upper bound (cutoff) captured before the query.

    Docs edited during the pass (updated_at > cutoff) are excluded from this pass
    and picked up on the next one, preventing the data-loss window that existed
    when the watermark was set to now() at the END of the pass.
    """
    prompt_dir = _make_prompt_dir(tmp_path)
    store = _make_store(watermark=_WATERMARK, changed_docs=[])

    with patch("curator.loops.PostgresVaultFS") as mock_fs_cls:
        mock_fs_cls.return_value = _make_fs()
        await run_curation_pass(
            pool=None,
            kb_row=_KB_ROW,
            store=store,
            llm=_make_llm(),
            prompt_dir=prompt_dir,
            settings=_CURATOR_CFG,
        )

    # Must be called with 3 positional args: kb_id, since (watermark), cutoff
    store.docs_changed_since.assert_called_once()
    args = store.docs_changed_since.call_args.args
    assert len(args) == 3, (
        f"Expected 3 args (kb_id, since, cutoff), got {len(args)}: {args}"
    )
    kb_id_arg, since_arg, cutoff_arg = args
    assert kb_id_arg == _KB_ID
    assert since_arg == _WATERMARK  # since = previous watermark
    # cutoff must be strictly after watermark and not in the future
    assert since_arg < cutoff_arg
    assert cutoff_arg <= datetime.now(timezone.utc)


async def test_pass_watermark_stops_at_first_unresolved_doc(tmp_path):
    """Watermark does not advance past the first unresolved document.

    Scenario: DOC_1 (resolved: proposal created), DOC_2 (unresolved: open proposal).
    Expected: set_watermark is called with DOC_1's updated_at, not cutoff.

    This guarantees DOC_2 (and any docs after it) are retried on the next pass.
    """
    prompt_dir = _make_prompt_dir(tmp_path)
    store = _make_store(watermark=_WATERMARK, changed_docs=[_DOC_1, _DOC_2])
    # DOC_1: no open proposal, DOC_2: open proposal (unresolved)
    store.has_open_proposal = AsyncMock(side_effect=[False, True])
    llm = _make_llm()

    with patch("curator.loops.PostgresVaultFS") as mock_fs_cls:
        mock_fs_cls.return_value = _make_fs()
        count = await run_curation_pass(
            pool=None,
            kb_row=_KB_ROW,
            store=store,
            llm=llm,
            prompt_dir=prompt_dir,
            settings=_CURATOR_CFG,
        )

    # Proposal created for DOC_1 only
    assert count == 1
    store.set_watermark.assert_called_once()
    # Watermark must stop at DOC_1's updated_at — NOT cutoff (would skip DOC_2 on retry)
    wm_arg = store.set_watermark.call_args.args[1]
    assert wm_arg == _DOC_1_UPDATED_AT


async def test_pass_skips_doc_with_open_proposal(tmp_path):
    """Skips documents that already have a pending or approved proposal."""
    prompt_dir = _make_prompt_dir(tmp_path)
    store = _make_store(watermark=_WATERMARK, changed_docs=[_DOC_1], has_open=True)
    llm = _make_llm()

    with patch("curator.loops.PostgresVaultFS") as mock_fs_cls:
        mock_fs_cls.return_value = _make_fs()
        count = await run_curation_pass(
            pool=None,
            kb_row=_KB_ROW,
            store=store,
            llm=llm,
            prompt_dir=prompt_dir,
            settings=_CURATOR_CFG,
        )

    assert count == 0
    store.insert_proposal.assert_not_called()
    llm.complete.assert_not_called()


async def test_pass_skips_on_malformed_llm_response(tmp_path):
    """When LLM returns unparseable text, no proposal is created and loop continues."""
    prompt_dir = _make_prompt_dir(tmp_path)
    store = _make_store(watermark=_WATERMARK, changed_docs=[_DOC_1])
    llm = _make_llm(response_text="this is not valid json at all")

    with patch("curator.loops.PostgresVaultFS") as mock_fs_cls:
        mock_fs_cls.return_value = _make_fs()
        count = await run_curation_pass(
            pool=None,
            kb_row=_KB_ROW,
            store=store,
            llm=llm,
            prompt_dir=prompt_dir,
            settings=_CURATOR_CFG,
        )

    # No crash, no proposal inserted, watermark call still made
    assert count == 0
    store.insert_proposal.assert_not_called()
    store.set_watermark.assert_called_once()


async def test_pass_advances_watermark_after_processing(tmp_path):
    """set_watermark is called after the pass, even when no docs changed."""
    prompt_dir = _make_prompt_dir(tmp_path)
    store = _make_store(watermark=_WATERMARK, changed_docs=[])

    with patch("curator.loops.PostgresVaultFS") as mock_fs_cls:
        mock_fs_cls.return_value = _make_fs()
        await run_curation_pass(
            pool=None,
            kb_row=_KB_ROW,
            store=store,
            llm=_make_llm(),
            prompt_dir=prompt_dir,
            settings=_CURATOR_CFG,
        )

    store.set_watermark.assert_called_once()
    # With no docs, all resolved → watermark advances to cutoff (> _WATERMARK)
    new_ts = store.set_watermark.call_args.args[1]
    assert new_ts > _WATERMARK


async def test_pass_watermark_none_sets_now_and_returns_zero(tmp_path):
    """When watermark is None (first activation), sets it to now and returns 0.

    No documents are processed: the existing backlog is intentionally ignored
    at activation. It can be cured on demand via the API (T-011).
    """
    prompt_dir = _make_prompt_dir(tmp_path)
    store = _make_store(watermark=None, changed_docs=[_DOC_1, _DOC_2])
    llm = _make_llm()

    with patch("curator.loops.PostgresVaultFS") as mock_fs_cls:
        mock_fs_cls.return_value = _make_fs()
        count = await run_curation_pass(
            pool=None,
            kb_row=_KB_ROW,
            store=store,
            llm=llm,
            prompt_dir=prompt_dir,
            settings=_CURATOR_CFG,
        )

    assert count == 0
    store.set_watermark.assert_called_once()
    # No doc processing when watermark is None
    store.docs_changed_since.assert_not_called()
    llm.complete.assert_not_called()


async def test_pass_unique_violation_insert_swallowed(tmp_path):
    """When insert_proposal returns None (absorbed UniqueViolation), no crash and not counted.

    The store absorbs only uq_open_proposal violations and returns None;
    the loop treats None as 'not resolved' (watermark does not advance past this doc).
    """
    prompt_dir = _make_prompt_dir(tmp_path)
    store = _make_store(watermark=_WATERMARK, changed_docs=[_DOC_1])
    store.insert_proposal = AsyncMock(return_value=None)  # uq_open_proposal path
    llm = _make_llm()

    with patch("curator.loops.PostgresVaultFS") as mock_fs_cls:
        mock_fs_cls.return_value = _make_fs()
        count = await run_curation_pass(
            pool=None,
            kb_row=_KB_ROW,
            store=store,
            llm=llm,
            prompt_dir=prompt_dir,
            settings=_CURATOR_CFG,
        )

    # None return → not counted, no crash, watermark call made (but not advancing past this doc)
    assert count == 0
    store.set_watermark.assert_called_once()


async def test_pass_no_insert_when_proposed_content_identical(tmp_path):
    """When the LLM returns the same content as the document, no proposal is inserted.

    The LLM may respond with the document unchanged (rationale: "no issues found").
    Inserting such a proposal causes churn:
      insert → approve → apply → version + 1 + updated_at bumped → doc back in queue.
    The fix: compare proposed_content with doc["content"]; if equal, skip the insert
    and treat the doc as resolved (watermark can advance past it).
    """
    # LLM returns exactly the same content as _DOC_1["content"]
    identical_response = (
        '{"proposed_content": "' + _DOC_1["content"] + '", '
        '"hunks": [], "rationale": "No changes needed", "category": "normalize"}'
    )
    prompt_dir = _make_prompt_dir(tmp_path)
    store = _make_store(watermark=_WATERMARK, changed_docs=[_DOC_1])
    llm = _make_llm(response_text=identical_response)

    with patch("curator.loops.PostgresVaultFS") as mock_fs_cls:
        mock_fs_cls.return_value = _make_fs()
        count = await run_curation_pass(
            pool=None,
            kb_row=_KB_ROW,
            store=store,
            llm=llm,
            prompt_dir=prompt_dir,
            settings=_CURATOR_CFG,
        )

    # No proposal inserted (no change to apply).
    assert count == 0
    store.insert_proposal.assert_not_called()
    # Doc treated as resolved → watermark advances to cutoff (not stuck at _WATERMARK).
    store.set_watermark.assert_called_once()
    new_wm = store.set_watermark.call_args.args[1]
    assert new_wm > _WATERMARK


# ---------------------------------------------------------------------------
# Tests — CuratorProposalStore.insert_proposal UniqueViolation narrowing
# ---------------------------------------------------------------------------


class _UqOpenProposalViolation(asyncpg.exceptions.UniqueViolationError):
    """Fake UniqueViolationError with constraint_name == 'uq_open_proposal'."""

    @property
    def constraint_name(self):
        return "uq_open_proposal"


class _PkViolation(asyncpg.exceptions.UniqueViolationError):
    """Fake UniqueViolationError with a different constraint (simulates PK violation)."""

    @property
    def constraint_name(self):
        return "curation_proposals_pkey"


def _store_with_pool_raising(exc):
    """Return a CuratorProposalStore whose pool.fetchrow raises exc."""
    pool = MagicMock()
    pool.fetchrow = AsyncMock(side_effect=exc)
    return CuratorProposalStore(pool)


async def test_store_insert_swallows_uq_open_proposal_violation():
    """insert_proposal returns None when the uq_open_proposal unique index fires."""
    store = _store_with_pool_raising(_UqOpenProposalViolation())
    result = await store.insert_proposal(
        kb_id=_KB_ID,
        document_id=_DOC_ID_1,
        proposed_content="content",
        hunks=[],
        rationale="reason",
        category="normalize",
        base_version=1,
        provider="ollama",
        model="llama3",
        prompt_version="abc123",
    )
    assert result is None


async def test_store_insert_reraises_other_unique_violation():
    """insert_proposal re-raises UniqueViolationError for constraints other than uq_open_proposal.

    A PK violation signals a programming error (duplicate UUID) and must not be silently
    discarded by the same guard intended for the concurrent-proposal race condition.
    """
    store = _store_with_pool_raising(_PkViolation())
    with pytest.raises(asyncpg.exceptions.UniqueViolationError):
        await store.insert_proposal(
            kb_id=_KB_ID,
            document_id=_DOC_ID_1,
            proposed_content="content",
            hunks=[],
            rationale="reason",
            category="normalize",
            base_version=1,
            provider="ollama",
            model="llama3",
            prompt_version="abc123",
        )


# ---------------------------------------------------------------------------
# Tests — run_apply_pass (T-009)
# ---------------------------------------------------------------------------


async def test_apply_pass_applies_approved_proposals():
    """Calls apply_curation for each approved proposal and counts applied."""
    approved = [
        {"id": _PROPOSAL_ID_1, "user_id": _USER_ID, "kb_id": _KB_ID},
    ]
    store = _make_store(approved_proposals=approved)
    fake_fs = _make_fs()  # returns {"ok": True, "status": "applied"}

    result = await run_apply_pass(
        pool=None,
        store=store,
        fs_factory=lambda user_id: fake_fs,
    )

    assert result.get("applied", 0) == 1
    fake_fs.apply_curation.assert_called_once_with(_PROPOSAL_ID_1)


async def test_apply_pass_aggregates_stale_on_conflict():
    """Stale proposals (version conflict) are counted separately from applied."""
    approved = [
        {"id": "prop-1", "user_id": _USER_ID, "kb_id": _KB_ID},
        {"id": "prop-2", "user_id": _USER_ID, "kb_id": _KB_ID},
    ]
    store = _make_store(approved_proposals=approved)
    fake_fs = MagicMock()
    fake_fs.apply_curation = AsyncMock(
        side_effect=[
            {"ok": True, "status": "applied"},
            {"ok": False, "reason": "stale"},
        ]
    )

    result = await run_apply_pass(
        pool=None,
        store=store,
        fs_factory=lambda user_id: fake_fs,
    )

    assert result.get("applied", 0) == 1
    assert result.get("stale", 0) == 1


# ---------------------------------------------------------------------------
# Mutation test
# ---------------------------------------------------------------------------


async def test_mutation_guard_prevents_duplicate_proposal(tmp_path):
    """Demonstrates that the has_open_proposal guard is structurally necessary.

    Scenario: same doc appears as changed in two consecutive passes
    (e.g. two workers checking at the same moment before either inserts).

    Pass 1: has_open returns False → proposal created (count = 1).
    Pass 2: has_open returns True (proposal now exists) → guard fires, no insert.

    Without the guard, pass 2 would call insert_proposal again, producing a
    second proposal for the same document (or hitting the unique index with
    an error). With the guard, only 1 total insert is made.
    """
    prompt_dir = _make_prompt_dir(tmp_path)

    # Pass 1: no existing proposal → proposal is created
    store = _make_store(watermark=_WATERMARK, changed_docs=[_DOC_1], has_open=False)
    with patch("curator.loops.PostgresVaultFS") as mock_fs_cls:
        mock_fs_cls.return_value = _make_fs()
        count1 = await run_curation_pass(
            pool=None,
            kb_row=_KB_ROW,
            store=store,
            llm=_make_llm(),
            prompt_dir=prompt_dir,
            settings=_CURATOR_CFG,
        )
    assert count1 == 1
    assert store.insert_proposal.call_count == 1

    # Pass 2: proposal now exists → guard fires, no duplicate insert
    store.has_open_proposal = AsyncMock(return_value=True)
    store.get_watermark = AsyncMock(return_value=_WATERMARK)
    store.docs_changed_since = AsyncMock(return_value=[_DOC_1])
    store.insert_proposal.reset_mock()

    with patch("curator.loops.PostgresVaultFS") as mock_fs_cls:
        mock_fs_cls.return_value = _make_fs()
        count2 = await run_curation_pass(
            pool=None,
            kb_row=_KB_ROW,
            store=store,
            llm=_make_llm(),
            prompt_dir=prompt_dir,
            settings=_CURATOR_CFG,
        )

    # Guard in place: second pass does not create a duplicate
    assert count2 == 0
    store.insert_proposal.assert_not_called()
