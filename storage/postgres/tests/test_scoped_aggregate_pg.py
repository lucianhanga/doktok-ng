from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from doktok_contracts.schemas import (
    AggregationIntent,
    Document,
    DocumentStatus,
    ExtractedRecord,
)
from doktok_storage_postgres import Database, PostgresDocumentRepository, PostgresRecordRepository

TENANT = "test-scoped"
OTHER_TENANT = "test-scoped-other"


def _doc(
    doc_id: str,
    tenant_id: str = TENANT,
    *,
    status: DocumentStatus = DocumentStatus.ACTIVE,
    document_date: date | None = None,
    title: str = "Invoice",
    summary: str | None = None,
    duplicate_of: str | None = None,
) -> Document:
    return Document(
        id=doc_id,
        tenant_id=tenant_id,
        sha256=uuid.uuid5(uuid.NAMESPACE_DNS, f"{tenant_id}:{doc_id}").hex * 2,
        original_filename=f"{doc_id}.pdf",
        title=title,
        summary=summary,
        status=status,
        document_date=document_date,
        duplicate_of=duplicate_of,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )


def _rec(
    doc_id: str,
    minor: int,
    *,
    day: int = 10,
    desc: str = "Chair",
    tenant_id: str = TENANT,
    currency: str = "EUR",
    direction: str = "debit",
) -> ExtractedRecord:
    return ExtractedRecord(
        id=uuid.uuid4().hex,
        tenant_id=tenant_id,
        document_id=doc_id,
        raw_text=f"2026-12-{day:02d} {desc} {minor / 100:.2f} {currency}",
        occurred_on=date(2026, 12, day),
        amount_minor=minor,
        currency=currency,
        direction=direction,
        merchant_raw="Hoefner",
        merchant_normalized="hoefner",
        description=desc,
    )


def _seed(db: Database) -> tuple[PostgresDocumentRepository, PostgresRecordRepository]:
    docs = PostgresDocumentRepository(db)
    recs = PostgresRecordRepository(db)
    d1 = _doc("sc-d1", document_date=date(2026, 11, 30), title="Hoefner Rechnung")
    d2 = _doc("sc-d2", document_date=date(2026, 12, 5), title="Stühle Bestellung")
    d_dup = _doc(
        "sc-dup",
        status=DocumentStatus.DUPLICATE,
        document_date=date(2026, 12, 5),
        duplicate_of="sc-d1",
    )
    d_other = _doc("sc-other", tenant_id=OTHER_TENANT, document_date=date(2026, 12, 5))
    for d in (d1, d2, d_dup, d_other):
        docs.add(d)
    recs.replace_for_document(
        TENANT,
        "sc-d1",
        [
            _rec("sc-d1", 18000, day=3, desc="Lederstuhl schwarz"),
            _rec("sc-d1", 12900, day=4, desc="Hängematte a_b"),
        ],
    )
    recs.replace_for_document(TENANT, "sc-d2", [_rec("sc-d2", 5000, day=12, desc="Chair cover")])
    recs.replace_for_document(
        TENANT, "sc-dup", [_rec("sc-dup", 99900, day=12, desc="Stuhl duplicate")]
    )
    recs.replace_for_document(
        OTHER_TENANT, "sc-other", [_rec("sc-other", 77700, day=12, tenant_id=OTHER_TENANT)]
    )
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO document_chunks (id, tenant_id, document_id, version_id, text) "
            "VALUES (%s, %s, %s, %s, %s)",
            ("sc-chunk-1", TENANT, "sc-d1", "v1", "Beleg über Polsterstühle im Wohnzimmer"),
        )
    return docs, recs


def test_scoped_aggregate_filters_and_active_materialization(db: Database) -> None:
    _, recs = _seed(db)

    assert recs.aggregate(TENANT, AggregationIntent(document_ids=[])).count == 0
    only_d2 = recs.aggregate(TENANT, AggregationIntent(document_ids=["sc-d2"]))
    assert only_d2.count == 1 and only_d2.by_currency[0].total_minor == 5000

    # text_terms OR + fold ("Lederstuhl" contains folded "stuhl").
    term_res = recs.aggregate(
        TENANT, AggregationIntent(text_terms=["stuhl"], document_ids=["sc-d1", "sc-d2"])
    )
    assert term_res.count == 1 and term_res.by_currency[0].total_minor == 18000
    assert recs.aggregate(TENANT, AggregationIntent(text_terms=["Hängematte"])).count == 1

    # Wildcard '_' must be literal (F-38): 'a_b' matches Hängematte a_b, not 'axb'.
    wild = recs.aggregate(TENANT, AggregationIntent(text_terms=["a_b"]))
    assert wild.count == 1 and wild.samples[0].amount_minor == 12900
    wild_pct = recs.aggregate(TENANT, AggregationIntent(text_terms=["100%"]))
    assert wild_pct.count == 0

    excl = recs.aggregate(
        TENANT,
        AggregationIntent(document_ids=["sc-d1"], text_terms=["stuhl"], exclude_terms=["leder"]),
    )
    assert excl.count == 0

    # time_basis: payment_date 2026-12-03..31 vs document_date in Nov 2026.
    pay_nov = recs.aggregate(
        TENANT,
        AggregationIntent(
            date_from=date(2026, 11, 1), date_to=date(2026, 11, 30), time_basis="payment_date"
        ),
    )
    assert pay_nov.count == 0
    doc_nov = recs.aggregate(
        TENANT,
        AggregationIntent(
            date_from=date(2026, 11, 1), date_to=date(2026, 11, 30), time_basis="document_date"
        ),
    )
    assert doc_nov.count == 2  # both records of sc-d1 whose d.document_date is 2026-11-30

    # Materialize mode: active-only + cross-tenant isolation + exact full-set SQL sum.
    mat = recs.aggregate(
        TENANT, AggregationIntent(direction="debit", materialize_limit=100, sample_limit=5)
    )
    assert mat.rows_truncated is False
    assert {r.document_id for r in mat.materialized_rows} == {"sc-d1", "sc-d2"}
    assert mat.count == 3 and mat.by_currency[0].total_minor == 35900
    assert sum(r.amount_minor or 0 for r in mat.materialized_rows) == 35900
    # Materialized rows ordered occurred_on ASC NULLS LAST, id.
    assert mat.materialized_rows[0].occurred_on == date(2026, 12, 3)

    trunc = recs.aggregate(TENANT, AggregationIntent(direction="debit", materialize_limit=2))
    assert trunc.rows_truncated is True and len(trunc.materialized_rows) == 2
    assert trunc.by_currency[0].total_minor == 35900 and trunc.by_currency[0].count == 3

    # Legacy mode unchanged (includes non-active docs when unscoped).
    legacy = recs.aggregate(TENANT, AggregationIntent(direction="debit", merchant="Hoefner"))
    assert legacy.count == 4


def test_chunk_text_fold_matching_available(db: Database) -> None:
    _seed(db)
    with db.connection() as conn:
        row = conn.execute(
            "SELECT count(*) FROM document_chunks c WHERE c.tenant_id=%s "
            "AND doktok_fold(c.text) LIKE %s",
            (TENANT, "%polsterstuhl%"),
        ).fetchone()
    assert row is not None and row[0] == 1
