from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

from doktok_core.aggregation.eval_metrics import ace, nace, set_scores
from doktok_core.aggregation.format import format_aggregate_text
from doktok_core.aggregation.query_executor import QueryRunner, execute_aggregate
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_storage_postgres import Database
from psycopg.rows import dict_row

TENANT = "test-agg-sem-pg"


def _runner(db: Database) -> QueryRunner:
    def run(sql: str, params: Any) -> list[dict[str, Any]]:
        with db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            return [dict(r) for r in cur.execute(sql, tuple(params)).fetchall()]

    return run


def _doc(
    db: Database,
    did: str,
    title: str,
    *,
    doc_date: date | None,
    created: datetime,
) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO documents (id, tenant_id, sha256, original_filename, title, status, "
            "document_date, created_at) VALUES (%s,%s,%s,%s,%s,'active',%s,%s)",
            (
                did,
                TENANT,
                f"{abs(hash(did)) % 10**50:050d}",
                f"{did}.pdf",
                title,
                doc_date,
                created,
            ),
        )


def _chunk(db: Database, did: str, text: str) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO document_chunks (id, tenant_id, document_id, version_id, "
            "page_start, text) "
            "VALUES (%s,%s,%s,'',1,%s)",
            (f"ch-{did}", TENANT, did, text),
        )


def _person(db: Database, did: str, name: str) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO document_entities (id, tenant_id, document_id, entity_text, "
            "entity_type, normalized_value) VALUES (%s,%s,%s,%s,'PERSON',%s)",
            (f"de-{did}-{abs(hash(name)) % 10**8}", TENANT, did, name, name),
        )


def _prompt_candidates(prompt: str) -> list[dict[str, Any]]:
    block = prompt.split("Candidates array:\n", 1)[1].split("\n\nJSON response:", 1)[0]
    data = json.loads(block)
    assert isinstance(data, list)
    return data


def test_tier_b_real_sql_candidates_stub_judge_dedup_and_pagination(db: Database) -> None:
    paid_ids: set[str] = set()
    for i in range(30):
        did = f"sem-inv-{i:02d}"
        _doc(
            db,
            did,
            f"Rechnung {i:02d}",
            doc_date=date(2025, (i % 6) + 1, (i % 25) + 1),
            created=datetime(2025, 7, 1, tzinfo=UTC) + timedelta(hours=i),
        )
        is_paid = i < 10
        if is_paid:
            paid_ids.add(did)
        _chunk(db, did, "Bezahlt per Banküberweisung." if is_paid else "Offener Posten.")
    run = _runner(db)

    def judge(prompt: str) -> str:
        keep = [c["document_id"] for c in _prompt_candidates(prompt) if "Bezahlt" in c["snippet"]]
        # Inject a duplicate and a hallucinated ID — executor must filter/dedupe in Python.
        if keep:
            keep = [keep[0], keep[0], "ghost-id", *keep]
        return json.dumps({"keep_ids": keep})

    golden_plan = AggregatePlan(
        is_aggregate=True,
        operation="list",
        type_terms=["Rechnung"],
        semantic_criteria="already paid by bank transfer",
        limit=4,
        order="desc",
    )
    first = execute_aggregate(golden_plan, run, judge=judge, tenant_id=TENANT)
    assert first.is_tier_b and first.total_count == 10
    assert first.candidates_total == 30 and first.candidates_checked == 30
    assert first.candidates_unverified == 0 and first.all_candidates_checked

    cursor: str | None = None
    collected: list[str] = []
    while True:
        page_plan = golden_plan.model_copy(update={"cursor": cursor})
        page = execute_aggregate(page_plan, run, judge=judge, tenant_id=TENANT)
        collected.extend(it.document_id for it in page.items)
        assert page.total_count == 10
        if not page.has_more:
            break
        assert page.next_cursor is not None
        cursor = page.next_cursor

    assert len(collected) == 10 and len(set(collected)) == 10
    p, r, f1 = set_scores(collected, paid_ids)
    assert (p, r, f1) == (1.0, 1.0, 1.0)
    assert ace(len(collected), len(paid_ids)) == 0.0
    assert nace(len(collected), len(paid_ids)) == 0.0


def test_tier_b_real_sql_title_narrowing_zero_collapse_rollback(db: Database) -> None:
    # Titles do NOT contain the kind term; only body FTS matches -> naive title narrowing gives 0.
    for i in range(6):
        did = f"body-only-{i}"
        _doc(
            db,
            did,
            f"Scan Dokument {i}",
            doc_date=date(2025, 1, i + 1),
            created=datetime(2025, 2, 1, tzinfo=UTC),
        )
        _chunk(db, did, f"Führerschein Bescheinigung mit handschriftlicher Notiz {i}")

    run = _runner(db)
    golden_ids = {f"body-only-{i}" for i in (1, 3, 5)}

    def judge(prompt: str) -> str:
        keep = [
            c["document_id"] for c in _prompt_candidates(prompt) if c["document_id"] in golden_ids
        ]
        return json.dumps({"keep_ids": keep})

    plan = AggregatePlan(
        is_aggregate=True,
        operation="count",
        type_terms=["Führerschein"],
        semantic_criteria="contains handwritten note",
    )
    res = execute_aggregate(plan, run, judge=judge, tenant_id=TENANT)
    assert res.rolled_back_steps == ["title_kind_narrowing"]
    assert res.snapshots and len(res.snapshots[0]) == 6 and len(res.snapshots[-1]) == 6
    assert res.total_count == 3
    assert ace(res.total_count, len(golden_ids)) == 0.0
    assert nace(res.total_count, len(golden_ids)) == 0.0
    # Naive over-filtered (title-only) count would be 0 -> ACE/NACE non-zero without rollback.
    assert ace(0, len(golden_ids)) == 3.0
    assert set(res.sample_doc_ids) <= {it.document_id for it in res.items}


def test_tier_b_real_sql_failed_batch_and_budget_scope_math(db: Database) -> None:
    for i in range(30):
        did = f"bud-inv-{i:02d}"
        _doc(
            db,
            did,
            f"Rechnung {i:02d}",
            doc_date=date(2025, 1, i + 1),
            created=datetime(2025, 2, 1, tzinfo=UTC),
        )
        _chunk(db, did, "Banküberweisung")
    run = _runner(db)
    calls: list[int] = []

    def judge(prompt: str) -> str:
        calls.append(1)
        if len(calls) == 2:
            return "not valid json"
        ids = re.findall(r'"document_id":\s*"([^"]+)"', prompt)
        return json.dumps({"keep_ids": ids[:4]})

    plan = AggregatePlan(
        is_aggregate=True, operation="count", semantic_criteria="paid by bank transfer"
    )
    res = execute_aggregate(
        plan, run, judge=judge, judge_batch_size=10, judge_max_calls=3, tenant_id=TENANT
    )
    # Calls: 1 valid (10 checked, 4 kept), 2 bad (10 unverified), 3 valid (+10 checked, +4 kept).
    assert len(calls) == 3
    assert res.unverified_failed_batches == 1
    assert res.candidates_total == 30
    assert res.candidates_checked == 20
    assert res.candidates_unverified == 10
    assert res.candidates_total == res.candidates_checked + res.candidates_unverified
    assert res.total_count == 8
    txt = format_aggregate_text(plan, res, "en")
    for n in ("8", "20", "10", "30"):
        assert n in txt

    # Candidate cap test: cap 12 of 30 SQL candidates -> pool 12, 1 batch checks 5 -> 7 unverified.
    capped = execute_aggregate(
        AggregatePlan(is_aggregate=True, operation="count", semantic_criteria="x"),
        run,
        judge=lambda p: json.dumps({"keep_ids": re.findall(r'"document_id":\s*"([^"]+)"', p)[:1]}),
        candidate_cap=12,
        judge_batch_size=5,
        judge_max_calls=1,
        tenant_id=TENANT,
    )
    assert capped.candidates_total == 12 and capped.candidates_checked == 5
    assert capped.candidates_unverified == 7 and capped.total_count == 1
    assert any("30" in a and "12" in a for a in capped.assumptions)


def test_aggbench_golden_metrics_tier_a_count_list_extrema_group(db: Database) -> None:
    # Fixture tuple: (id, title, owner, doc_date, created_offset_hours, expected_kind_match)
    fixtures: list[tuple[str, str, str, date | None, int, bool]] = [
        ("g-p1", "Reisepass Lucian", "Lucian", date(2024, 3, 1), 1, True),
        ("g-p2", "Reisepass Viviana", "Viviana", date(2025, 6, 10), 2, True),
        ("g-p3", "Reisepass Daniel", "Lucian", date(2025, 6, 10), 3, True),  # tie with p2
        ("g-p4", "Reisepass older", "Lucian", date(2023, 12, 31), 4, True),
        ("g-p5", "Reisepass undated", "Viviana", None, 5, True),
        ("g-x1", "Abholschein für Reisepass", "Lucian", date(2025, 1, 1), 6, False),
        ("g-x2", "Quittung Gebühr Reisepass", "Viviana", date(2025, 1, 2), 7, False),
        ("g-x3", "Rechnung März", "Rewe", date(2025, 3, 3), 8, False),
    ]
    base_created = datetime(2025, 1, 1, tzinfo=UTC)
    golden_ids: set[str] = set()
    for did, title, owner, dd, off, is_kind in fixtures:
        _doc(db, did, title, doc_date=dd, created=base_created + timedelta(hours=off))
        _chunk(db, did, f"{title} Inhalt")
        _person(db, did, owner)
        if is_kind:
            golden_ids.add(did)

    run = _runner(db)
    plans = [
        AggregatePlan(
            is_aggregate=True,
            operation="count",
            doc_type="passport",
            type_terms=["Reisepass", "passport"],
            exclude_terms=["Abholschein", "Quittung"],
        ),
        AggregatePlan(
            is_aggregate=True,
            operation="list",
            doc_type="passport",
            type_terms=["Reisepass"],
            exclude_terms=["Abholschein", "Quittung"],
            limit=2,
        ),
    ]
    # Exact count ACE = 0, NACE = 0.
    count_res = execute_aggregate(plans[0], run, tenant_id=TENANT)
    assert ace(count_res.total_count, len(golden_ids)) == 0.0
    assert nace(count_res.total_count, len(golden_ids)) == 0.0

    # Exhaustive list set precision = recall = F1 = 1.0 across pages.
    list_cursor: str | None = None
    listed: list[str] = []
    while True:
        lp = plans[1].model_copy(update={"cursor": list_cursor})
        lres = execute_aggregate(lp, run, tenant_id=TENANT)
        listed.extend(it.document_id for it in lres.items)
        if not lres.has_more:
            break
        assert lres.next_cursor is not None
        list_cursor = lres.next_cursor
    assert set_scores(listed, golden_ids) == (1.0, 1.0, 1.0)

    # Extrema exact match against independent Python reference ordering (NULLS LAST, id ASC).
    golden_non_null = sorted(
        [f for f in fixtures if f[5] and f[3] is not None],
        key=lambda f: f[0],
    )
    null_items = sorted([f for f in fixtures if f[5] and f[3] is None], key=lambda f: f[0])

    for order in ("asc", "desc"):
        asc_sorted = (
            sorted(
                golden_non_null,
                key=lambda f: f[3] or date.min,
                reverse=(order == "desc"),
            )
            + null_items
        )
        expected_ids = [f[0] for f in asc_sorted[:2]]
        ext_plan = AggregatePlan(
            is_aggregate=True,
            operation="extremum",
            type_terms=["Reisepass"],
            exclude_terms=["Abholschein", "Quittung"],
            time_field="document_date",
            order=order,
            limit=2,
        )
        eres = execute_aggregate(ext_plan, run, tenant_id=TENANT)
        assert [it.document_id for it in eres.items] == expected_ids
        assert eres.null_date_count == 1

    # created_at (upload/import time) extremum: latest uploaded is g-p5 (offset 5).
    ext_up = execute_aggregate(
        AggregatePlan(
            is_aggregate=True,
            operation="extremum",
            type_terms=["Reisepass"],
            exclude_terms=["Abholschein", "Quittung"],
            time_field="created_at",
            order="desc",
            limit=1,
        ),
        run,
        tenant_id=TENANT,
    )
    assert ext_up.items[0].document_id == "g-p5"

    # Person group count over golden passport set: Lucian on p1, p3, p4 = 3; Viviana on p2, p5 = 2.
    grp = execute_aggregate(
        AggregatePlan(
            is_aggregate=True,
            operation="group_count",
            group_by="person",
            type_terms=["Reisepass"],
            exclude_terms=["Abholschein", "Quittung"],
        ),
        run,
        tenant_id=TENANT,
    )
    assert dict(grp.group_counts) == {"Lucian": 3, "Viviana": 2}
    assert ace([v for _, v in grp.group_counts], [3, 2]) == 0.0
