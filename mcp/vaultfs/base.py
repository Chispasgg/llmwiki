from abc import ABC, abstractmethod


class VaultFS(ABC):
    """Abstract virtual filesystem for the knowledge vault."""

    user_id: str

    @abstractmethod
    async def resolve_kb(self, slug: str) -> dict | None: ...

    @abstractmethod
    async def list_knowledge_bases(self) -> list[dict]: ...

    @abstractmethod
    async def get_document(
        self, kb_id: str, filename: str, dir_path: str
    ) -> dict | None: ...

    @abstractmethod
    async def find_document_by_name(self, kb_id: str, name: str) -> dict | None: ...

    @abstractmethod
    async def create_document(
        self,
        kb_id: str,
        filename: str,
        title: str,
        dir_path: str,
        file_type: str,
        content: str,
        tags: list[str],
        date: str | None = None,
        metadata: dict | None = None,
    ) -> dict: ...

    @abstractmethod
    async def update_document(
        self,
        doc_id: str,
        content: str,
        tags: list[str] | None = None,
        title: str | None = None,
        date: str | None = None,
        metadata: dict | None = None,
    ) -> dict | None: ...

    @abstractmethod
    async def archive_documents(self, doc_ids: list[str]) -> int: ...

    @abstractmethod
    async def list_documents(self, kb_id: str) -> list[dict]: ...

    @abstractmethod
    async def list_documents_with_content(self, kb_id: str) -> list[dict]: ...

    @abstractmethod
    async def get_pages(self, doc_id: str, page_nums: list[int]) -> list[dict]: ...

    @abstractmethod
    async def get_all_pages(self, doc_id: str) -> list[dict]: ...

    @abstractmethod
    async def search_chunks(
        self,
        kb_id: str,
        query: str,
        limit: int,
        path_filter: str | None = None,
        tags: list[str] | None = None,
    ) -> list[dict]: ...

    @abstractmethod
    async def load_source_bytes(self, doc: dict) -> bytes | None: ...

    @abstractmethod
    async def load_image_bytes(self, doc_id: str, image_id: str) -> bytes | None: ...

    @abstractmethod
    def write_to_disk(self, dir_path: str, filename: str, content: str) -> bool: ...

    @abstractmethod
    def delete_from_disk(self, docs: list[dict]) -> None: ...

    @abstractmethod
    async def delete_references(self, source_doc_id: str) -> None: ...

    @abstractmethod
    async def upsert_reference(
        self,
        source_id: str,
        target_id: str,
        kb_id: str,
        ref_type: str,
        page: int | None,
    ) -> None: ...

    @abstractmethod
    async def propagate_staleness(self, doc_id: str) -> None: ...

    @abstractmethod
    async def get_backlinks(self, doc_id: str) -> list[dict]: ...

    @abstractmethod
    async def get_forward_references(self, doc_id: str) -> list[dict]: ...

    @abstractmethod
    async def find_uncited_sources(self, kb_id: str) -> list[dict]: ...

    @abstractmethod
    async def find_stale_pages(self, kb_id: str) -> list[dict]: ...

    @abstractmethod
    async def apply_str_replace(
        self,
        doc_id: str,
        old_text: str,
        new_text: str,
        tags: list[str] | None = None,
    ) -> dict:
        """Atomically re-match old_text against the CURRENT content and replace it.

        Returns {"ok": True, ...} on success or {"ok": False, "reason": ...} on
        not_found / conflict, without writing anything on failure. Derives date/metadata
        from the resulting content's frontmatter.
        """
        ...

    @abstractmethod
    async def apply_curation(self, proposal_id: str) -> dict:
        """Apply an approved curation proposal atomically (all-or-nothing).

        In a single transaction: locks the proposal and the document, verifies KB
        authorization (kb_mismatch guard from independent FK paths), detects drift via
        CAS on ``version`` vs ``base_version``, snapshots the previous content to
        ``document_history``, updates the document with ``proposed_content``, and marks
        the proposal ``applied``.

        Post-commit derived data (chunks, document_references, staleness propagation)
        are updated outside the lock and are best-effort: failures are logged and do not
        revert the application (the document is already updated and versioned atomically).

        Returns:
            ``{"ok": True, "status": "applied"}`` — applied successfully.
            ``{"ok": False, "reason": "not_found"}``    — proposal id unknown.
            ``{"ok": False, "reason": "not_approved"}`` — proposal exists but is not in
                the ``approved`` state.
            ``{"ok": False, "reason": "kb_mismatch"}``  — document KB ≠ proposal KB.
            ``{"ok": False, "reason": "stale"}``        — doc version ≠ base_version;
                proposal is marked ``stale`` before returning.

        Hosted-only. ``SqliteVaultFS`` raises ``NotImplementedError``.
        """
        ...
