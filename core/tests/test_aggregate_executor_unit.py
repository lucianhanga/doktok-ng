from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from doktok_core.aggregation.query_executor import (
    decode_cursor,
    encode_cursor,
    execute_aggregate,
)
from doktok_core.aggregation.query_plan import AggregatePlan


class _ScriptedRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[Any]]] = []

    def __call__(self, sql: str, params: Any) -> list[dict[str, Any]]:
        self.calls.append((sql, list(params)))
        if "FROM kg_entity_mentions" in sql and "SELECT DISTINCT m.document_id" in sql:
            return [{"doc_id": "d1"}]
        if "FROM kg_entities" in sql and "UNION" in sql:
            return [{"cid": "canon-1"}]
        if " AS grp" in sql and "GROUP BY" in sql:
            if "document_category_links" in sql:
                return [{"grp": "Bills", "n": 2, "rep_doc_id": "d1"}]
            return [
                {"grp": "Lucian", "n": 2, "rep_doc_id": "d1"},
                {"grp": "Viviana", "n": 1, "rep_doc_id": "d2"},
            ]
        if "COUNT(DISTINCT d.id)" in sql:
            return [{"n": 2}]
        if "SELECT d.id AS document_id" in sql:
            return [
                {
                    "document_id": "d1",
                    "title": "Reisepass A",
                    "original_filename": "a.pdf",
                    "document_date": date(2025, 1, 2),
                    "created_at": datetime(2025, 2, 1, tzinfo=UTC),
                    "snippet": "Pass 1",
                    "page_start": 1,
                    "chunk_id": "c1",
                    "person_names": ["Lucian", "Lucian", "Viviana"],
                },
                {
                    "document_id": "d2",
                    "title": "Reisepass B",
                    "original_filename": "b.pdf",
                    "document_date": None,
                    "created_at": datetime(2025, 2, 2, tzinfo=UTC),
                    "snippet": "",
                    "page_start": None,
                    "chunk_id": None,
                    "person_names": ["Lucian"],
                },
            ]
        return []


def test_cursor_roundtrip_and_invalid_cursor_safe() -> None:
    cur = encode_cursor("2025-01-02", "doc-1")
    assert isinstance(cur, str) and decode_cursor(cur) == ("2025-01-02", "doc-1")
    assert decode_cursor("not-valid-base64!!!") is None
    null_cur = encode_cursor(None, "doc-last")
    assert decode_cursor(null_cur) == (None, "doc-last")


def test_tier_a_count_person_kg_and_fold_sql() -> None:
    runner = _ScriptedRunner()
    plan = AggregatePlan(
        is_aggregate=True,
        operation="count",
        doc_type="passport",
        type_terms=["Reisepass", "Führerschein"],
        entity="Lucian Hanga",
    )
    res = execute_aggregate(plan, runner)
    assert res.total_count == 2
    assert set(res.sample_doc_ids) == {"d1", "d2"}
    assert "title/filename" in res.scope_label and "mention" in res.scope_label
    joined_sql = "\n".join(sql for sql, _ in runner.calls)
    assert "doktok_fold" in joined_sql
    assert "unaccent(" not in joined_sql.lower()
    count_sql, count_params = next(
        (sql, p) for sql, p in runner.calls if "COUNT(DISTINCT d.id)" in sql
    )
    assert "d.id = ANY(%s::text[])" in count_sql
    assert ["d1"] in count_params or ["d1", "d2"] in count_params or "d1" in str(count_params)


def test_group_count_person_sql_group_by_and_group_refs() -> None:
    runner = _ScriptedRunner()
    plan = AggregatePlan(is_aggregate=True, operation="group_count", group_by="person")
    res = execute_aggregate(plan, runner)
    assert dict(res.group_counts).get("Lucian") == 2
    assert dict(res.group_counts).get("Viviana") == 1
    group_sql = next(sql for sql, _ in runner.calls if " AS grp" in sql)
    assert "GROUP BY ge.normalized_value" in group_sql and "COUNT(DISTINCT d.id)" in group_sql
    assert "(array_agg(d.id ORDER BY d.id))[1]" in group_sql
    # Group SQL params = w.params only (no lateral snippet params prepended).
    group_params = next(p for sql, p in runner.calls if " AS grp" in sql)
    count_sql_params = next(
        p for sql, p in runner.calls if sql.startswith("SELECT COUNT(DISTINCT d.id)")
    )
    assert group_params == count_sql_params
    # group_refs map 1:1 to items citations for real representative docs.
    assert res.group_refs == [1, 2] and len(res.items) == 2
    assert [it.document_id for it in res.items] == ["d1", "d2"]


def test_person_fallback_to_document_entities_passes_ids_to_filter() -> None:
    calls: list[tuple[str, list[Any]]] = []

    def fake(sql: str, params: Any) -> list[dict[str, Any]]:
        calls.append((sql, list(params)))
        if "FROM kg_entity_mentions" in sql:
            return []
        if "FROM document_entities" in sql and "SELECT DISTINCT document_id" in sql:
            return [{"doc_id": "fallback-doc"}]
        if "COUNT(DISTINCT d.id)" in sql:
            return [{"n": 1}]
        return []

    plan = AggregatePlan(is_aggregate=True, operation="count", entity="Viviana")
    res = execute_aggregate(plan, fake)
    assert res.total_count == 1
    count_params = next(p for sql, p in calls if "COUNT(DISTINCT d.id)" in sql)
    flat_lists = [v for v in count_params if isinstance(v, list)]
    assert ["fallback-doc"] in flat_lists


def test_cursor_continuation_used_in_list_sql() -> None:
    runner = _ScriptedRunner()
    cur = encode_cursor("2025-01-02", "d1")
    plan = AggregatePlan(is_aggregate=True, operation="list", cursor=cur, limit=10, order="asc")
    execute_aggregate(plan, runner)
    row_sql, row_params = next(
        (sql, p) for sql, p in runner.calls if "SELECT d.id AS document_id" in sql
    )
    assert "NULLS LAST" in row_sql and "d.id ASC" in row_sql
    assert "2025-01-02" in row_params and "d1" in row_params
    assert row_params[-1] == 11  # fetch limit + 1 to compute has_more


def test_extremum_without_semantic_criteria_keeps_title_only_prefilter() -> None:
    runner = _ScriptedRunner()
    plan = AggregatePlan(
        is_aggregate=True,
        operation="extremum",
        doc_type="passport",
        type_terms=["passport"],
        limit=1,
    )
    res = execute_aggregate(plan, runner, tenant_id="t")
    assert res.is_tier_b is False
    sql_texts = "\n".join(sql for sql, _ in runner.calls if "documents d" in sql)
    assert "tsv @@ to_tsquery" not in sql_texts
    assert "doktok_fold(COALESCE(d.title, '')) LIKE" in sql_texts
    for sql, params in runner.calls:
        assert sql.count("%s") == len(params)


def test_tier_b_extremum_broadens_prefilter_and_skips_title_only_narrowing() -> None:
    from doktok_core.aggregation.query_executor import execute_aggregate as _exec

    rows = [
        {
            "document_id": "new-letter",
            "title": "Bitte um Kontrolluntersuchungen",
            "original_filename": "scan-2026-12-16.pdf",
            "document_date": date(2026, 12, 16),
            "created_at": datetime(2026, 12, 16, tzinfo=UTC),
            "snippet": "Sehr geehrter Herr Dr Keilmann, wegen Daniel ...",
            "page_start": 1,
            "chunk_id": "c-new",
            "person_names": [],
        },
        {
            "document_id": "old-spz",
            "title": "SPZ-Brief",
            "original_filename": "spz.pdf",
            "document_date": date(2026, 3, 5),
            "created_at": datetime(2026, 3, 5, tzinfo=UTC),
            "snippet": "Brief vom März",
            "page_start": 1,
            "chunk_id": "c-old",
            "person_names": [],
        },
    ]
    seen: list[tuple[str, list[Any]]] = []
    judged_ids: list[str] = []

    def fake(sql: str, params: Any) -> list[dict[str, Any]]:
        seen.append((sql, list(params)))
        if "COUNT(DISTINCT d.id)" in sql:
            return [{"n": len(rows)}]
        if "SELECT d.id AS document_id" in sql:
            return rows[: int(params[-1])]
        return []

    def judge(prompt: str) -> str:
        import re

        ids = re.findall(r'"document_id":\s*"([^"]+)"', prompt)
        judged_ids.extend(ids)
        return '{"keep_ids": ["new-letter"]}'

    plan = AggregatePlan(
        is_aggregate=True,
        operation="extremum",
        doc_type="Brief",
        type_terms=["Brief"],
        semantic_criteria="letter about Daniel",
        order="desc",
        limit=1,
    )
    res = _exec(plan, fake, judge=judge, tenant_id="t")
    assert res.is_tier_b is True
    count_sql, count_params = next((sql, p) for sql, p in seen if "COUNT(DISTINCT d.id)" in sql)
    assert "doktok_fold(COALESCE(d.title, '')) LIKE" in count_sql
    assert "OR EXISTS (SELECT 1 FROM document_chunks" in count_sql
    assert "tsv @@ to_tsquery" in count_sql
    assert count_sql.count("%s") == len(count_params)
    for sql, params in seen:
        assert sql.count("%s") == len(params)

    fetch_sql = next(sql for sql, _ in seen if "SELECT d.id AS document_id" in sql)
    assert "ORDER BY d.document_date DESC NULLS LAST" in fetch_sql
    assert judged_ids == ["new-letter", "old-spz"]
    assert res.candidates_total == 2 and res.candidates_checked == 2
    assert res.all_candidates_checked is True
    assert [it.document_id for it in res.items] == ["new-letter"]


def test_tier_b_extremum_tsquery_none_falls_back_to_title_clause(
    monkeypatch: Any,
) -> None:
    import doktok_core.aggregation.query_executor as qe

    monkeypatch.setattr(qe, "build_fts_tsquery", lambda *a, **k: None)
    seen: list[tuple[str, list[Any]]] = []

    def fake(sql: str, params: Any) -> list[dict[str, Any]]:
        seen.append((sql, list(params)))
        if "COUNT(DISTINCT d.id)" in sql:
            return [{"n": 1}]
        return []

    plan = AggregatePlan(
        is_aggregate=True,
        operation="extremum",
        type_terms=["Brief"],
        semantic_criteria="letter about Daniel",
        limit=1,
    )
    qe.execute_aggregate(
        plan,
        fake,
        judge=lambda p: '{"keep_ids": []}',
        tenant_id="t",
    )
    count_sql, count_params = next((sql, p) for sql, p in seen if "COUNT(DISTINCT d.id)" in sql)
    assert "doktok_fold(COALESCE(d.title, '')) LIKE" in count_sql
    assert "to_tsquery" not in count_sql
    assert "()" not in count_sql
    for sql, params in seen:
        assert sql.count("%s") == len(params)


def test_count_specific_kind_still_allows_fulltext_kind_match() -> None:
    runner = _ScriptedRunner()
    plan = AggregatePlan(is_aggregate=True, operation="count", doc_type="passport")
    execute_aggregate(plan, runner, tenant_id="t")
    count_sql = next(sql for sql, _ in runner.calls if "COUNT(DISTINCT d.id)" in sql)
    assert "tsv @@ to_tsquery" in count_sql


def test_strip_honorifics_removes_titles_keeps_names() -> None:
    from doktok_core.aggregation.query_executor import _strip_honorifics

    assert _strip_honorifics("Herr Keilmann") == "Keilmann"
    assert _strip_honorifics("Herrn Keilmann") == "Keilmann"
    assert _strip_honorifics("Frau Dr. med. Keilmann") == "Keilmann"
    assert _strip_honorifics("Dr. med. Keilmann") == "Keilmann"
    assert _strip_honorifics("Dr. med. Pascal Keilmann") == "Pascal Keilmann"
    assert _strip_honorifics("Prof. Müller") == "Müller"
    assert _strip_honorifics("Mrs. Smith") == "Smith"
    assert _strip_honorifics("Herrn") == ""


def test_person_doc_ids_unions_kg_mentions_and_document_entities_deduped() -> None:
    from doktok_core.aggregation.query_executor import _person_doc_ids_for_tenant

    seen_patterns: list[str] = []

    def fake(sql: str, params: Any) -> list[dict[str, Any]]:
        if "FROM kg_entities e" in sql and "UNION" in sql:
            exact = params[2] if params[1] == "PERSON" else params[1]
            seen_patterns.extend(exact)
            return [{"cid": "canon-k"}]
        if "FROM kg_entity_mentions" in sql:
            return [{"doc_id": "doc-kg-1"}, {"doc_id": "doc-shared"}]
        if "FROM document_entities" in sql:
            seen_patterns.append(str(params[-2]))
            return [{"doc_id": "doc-shared"}, {"doc_id": "doc-de-1"}]
        return []

    for surface in ("Herr Keilmann", "Dr. med. Keilmann"):
        seen_patterns.clear()
        plan = AggregatePlan(is_aggregate=True, operation="extremum", entity=surface)
        assumptions: list[str] = []
        ids, _ = _person_doc_ids_for_tenant("t1", plan, fake, assumptions)
        assert ids == ["doc-de-1", "doc-kg-1", "doc-shared"]
        assert any("keilmann" in p for p in seen_patterns)
        assert not any("herr" in p for p in seen_patterns)


def test_group_count_over_2000_rows_full_sql_grouping_person_and_category() -> None:
    for gb in ("person", "category"):
        calls: list[tuple[str, list[Any]]] = []

        def fake_runner(
            sql: str,
            params: Any,
            calls: list[tuple[str, list[Any]]] = calls,
            gb: str = gb,
        ) -> list[dict[str, Any]]:
            p = list(params)
            calls.append((sql, p))
            if " AS grp" in sql and "GROUP BY" in sql:
                # SQL returns full aggregate counts across 2,500 docs (not row sample).
                if gb == "category":
                    return [
                        {"grp": f"Cat{i:03d}", "n": 20, "rep_doc_id": f"doc-{i:04d}"}
                        for i in range(120)
                    ]
                return [
                    {"grp": f"Person{i:03d}", "n": 21, "rep_doc_id": f"doc-{i:04d}"}
                    for i in range(120)
                ]
            if "COUNT(DISTINCT d.id)" in sql:
                return [{"n": 2500}]
            if "SELECT d.id AS document_id" in sql:
                # Hydration query returns representative items for requested ids.
                req_ids = next((x for x in p if isinstance(x, list)), [])
                out = []
                for rid in req_ids:
                    idx = int(str(rid).split("-")[-1])
                    out.append(
                        {
                            "document_id": str(rid),
                            "title": f"Doc {idx}",
                            "original_filename": f"{rid}.pdf",
                            "document_date": date(2025, 1, 1),
                            "created_at": datetime(2025, 1, 1, tzinfo=UTC),
                            "snippet": "s",
                            "page_start": 1,
                            "chunk_id": f"c-{rid}",
                            "person_names": [f"Person{idx:03d}"],
                            "category_names": [f"Cat{idx:03d}"],
                        }
                    )
                return out
            return []

        plan = AggregatePlan(
            is_aggregate=True,
            operation="group_count",
            group_by=gb,
            limit=50,
        )
        res = execute_aggregate(plan, fake_runner, tenant_id="t1", group_row_cap=2000)
        assert res.total_count == 2500
        assert len(res.group_counts) == 120
        # Group SQL uses GROUP BY + array_agg and no LIMIT; params equal w.params only.
        group_sqls = [(s, p) for s, p in calls if " AS grp" in s]
        assert len(group_sqls) == 1
        gs, gp = group_sqls[0]
        assert "GROUP BY" in gs and "array_agg(d.id ORDER BY d.id)" in gs and "LIMIT" not in gs
        if gb == "category":
            assert "document_category_links gl" in gs and "categories gc" in gs
        else:
            assert "document_entities ge" in gs and "ge.entity_type = 'PERSON'" in gs
        count_params = next(p for s, p in calls if s.startswith("SELECT COUNT(DISTINCT d.id)"))
        assert gp == count_params  # w.params only, no lateral snippet params prepended

        # At most 50 representative items, group_refs aligned to group order.
        assert len(res.items) <= 50 and len(res.items) == 50
        assert len(res.group_refs) == 120 and res.group_refs[:50] == list(range(1, 51))
        assert res.group_refs[50:] == [None] * 70


def test_specific_extremum_without_criteria_uses_tier_a_zero_judge() -> None:
    from doktok_core.aggregation.format import format_aggregate_answer

    judge_calls: list[str] = []
    runner = _ScriptedRunner()
    plan = AggregatePlan(
        is_aggregate=True,
        operation="extremum",
        doc_type="passport",
        type_terms=["passport"],
        semantic_criteria=None,
        limit=1,
    )

    def _judge(prompt: str) -> str:
        judge_calls.append(prompt)
        return "{}"

    res = execute_aggregate(plan, runner, judge=_judge, tenant_id="t1")
    assert res.is_tier_b is False and judge_calls == []
    ans = format_aggregate_answer(plan, res, "en")
    assert ans.grounded and ans.citations and "[1]" in ans.answer
