"""In-memory per-user document favorites adapter (#1317), mirrors Postgres contract."""

from __future__ import annotations

from collections.abc import Sequence


class InMemoryDocumentFavoriteRepository:
    def __init__(self) -> None:
        self._rows: set[tuple[str, str, str]] = set()

    def favorite_ids_for_documents(
        self, tenant_id: str, user_id: str, document_ids: Sequence[str]
    ) -> set[str]:
        wanted = set(document_ids)
        return {
            doc_id
            for t, u, doc_id in self._rows
            if t == tenant_id and u == user_id and doc_id in wanted
        }

    def set_favorites(
        self, tenant_id: str, user_id: str, document_ids: Sequence[str], favorite: bool
    ) -> int:
        changed = 0
        for doc_id in dict.fromkeys(document_ids):
            if not doc_id:
                continue
            key = (tenant_id, user_id, doc_id)
            if favorite and key not in self._rows:
                self._rows.add(key)
                changed += 1
            elif not favorite and key in self._rows:
                self._rows.discard(key)
                changed += 1
        return changed
