"""PostgreSQL adapters and migrations."""

from doktok_storage_postgres.db import Database, migrate
from doktok_storage_postgres.document_favorites import PostgresDocumentFavoriteRepository
from doktok_storage_postgres.history import PostgresSearchHistoryRepository
from doktok_storage_postgres.mem0_store import PostgresLongTermMemoryStore
from doktok_storage_postgres.repositories import (
    PostgresAppSettingsRepository,
    PostgresAuditLogRepository,
    PostgresCategoryRepository,
    PostgresChatThreadRepository,
    PostgresChunkRepository,
    PostgresDocumentNoteRepository,
    PostgresDocumentRepository,
    PostgresEmbeddingProjectionRepository,
    PostgresEntityRepository,
    PostgresFeatureRepository,
    PostgresIngestionJobRepository,
    PostgresKnowledgeGraphRepository,
    PostgresLexicalTermExtractor,
    PostgresMemoryRepository,
    PostgresProjectionRequestRepository,
    PostgresRecordRepository,
    PostgresStatsRepository,
    PostgresTagRepository,
    PostgresTenantRegistry,
    PostgresUserPreferenceRepository,
)

__version__ = "0.3.0"

__all__ = [
    "Database",
    "PostgresLongTermMemoryStore",
    "PostgresDocumentFavoriteRepository",
    "PostgresSearchHistoryRepository",
    "PostgresAppSettingsRepository",
    "PostgresAuditLogRepository",
    "PostgresCategoryRepository",
    "PostgresChatThreadRepository",
    "PostgresChunkRepository",
    "PostgresDocumentNoteRepository",
    "PostgresDocumentRepository",
    "PostgresEmbeddingProjectionRepository",
    "PostgresEntityRepository",
    "PostgresFeatureRepository",
    "PostgresIngestionJobRepository",
    "PostgresKnowledgeGraphRepository",
    "PostgresLexicalTermExtractor",
    "PostgresMemoryRepository",
    "PostgresProjectionRequestRepository",
    "PostgresRecordRepository",
    "PostgresTagRepository",
    "PostgresStatsRepository",
    "PostgresTenantRegistry",
    "PostgresUserPreferenceRepository",
    "migrate",
]
