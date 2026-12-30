"""In-memory per-user document favorites adapter (#1317), mirrors Postgres contract."""

from __future__ import annotations

from collections.abc import Sequence


class InMemoryDocumentFavoriteRepository:
    def __init__(self, document_tenants: dict[str, str] | None = None) -> None:
        self._rows: dict[tuple[str, str, str], int] = {}
        self._seq = 0
        self._document_tenants = document_tenants

    def favorite_ids_for_documents(
        self, tenant_id: str, user_id: str, document_ids: Sequence[str]
    ) -> set[str]:
        wanted = set(document_ids)
        return {
            doc_id
            for t, u, doc_id in self._rows
            if t == tenant_id and u == user_id and doc_id in wanted
        }

    def list_favorite_ids(self, tenant_id: str, user_id: str) -> list[str]:
        entries = [
            (seq, doc_id)
            for (t, u, doc_id), seq in self._rows.items()
            if t == tenant_id and u == user_id
        ]
        entries.sort(key=lambda item: (-item[0], item[1]))
        return [doc_id for _, doc_id in entries]

    def set_favorites(
        self, tenant_id: str, user_id: str, document_ids: Sequence[str], favorite: bool
    ) -> int:
        changed = 0
        for doc_id in dict.fromkeys(document_ids):
            if not doc_id:
                continue
            key = (tenant_id, user_id, doc_id)
            if (
                favorite
                and self._document_tenants is not None
                and self._document_tenants.get(doc_id) != tenant_id
            ):
                continue
            if favorite and key not in self._rows:
                self._seq += 1
                self._rows[key] = self._seq
                changed += 1
            elif not favorite and key in self._rows:
                del self._rows[key]
                changed += 1
        return changed
