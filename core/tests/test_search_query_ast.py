"""Pure unit tests for Conversational Search AST validation, ids, and formula (#1259)."""

from __future__ import annotations

import re

import pytest
from doktok_core.search.query_ast import (
    GroupNode,
    ast_to_dict,
    format_query_formula,
    normalize_ast,
    validate_ast_bounds,
)


def _rule(
    field: str = "title", operator: str = "contains", value: str = "Lucian", **kw: object
) -> dict[str, object]:
    return {"kind": "rule", "field": field, "operator": operator, "value": value, **kw}


def _group(
    children: list[dict[str, object]], combinator: str = "and", not_: bool = False
) -> dict[str, object]:
    return {
        "kind": "group",
        "combinator": combinator,
        "not": not_,
        "children": children,
    }


def test_canonical_formula_and_id_preservation() -> None:
    raw = _group(
        [
            _rule("title", "contains", "Lucian", id="keep_title"),
            _group(
                [
                    _rule("title", "contains", "daniel", id="d1"),
                    _rule("title", "contains", "viviana", id="v1"),
                ],
                combinator="or",
                not_=True,
            ),
            _group(
                [
                    _rule("any", "contains", "KFZ", id="kfz"),
                    _rule("any", "contains", "PKW", id="pkw"),
                ],
                combinator="or",
            ),
        ]
    )
    ast = normalize_ast(raw)
    assert ast.id is not None
    ids = [c.id for c in ast.children]
    assert ids[0] == "keep_title"
    assert format_query_formula(ast) == (
        'title:"Lucian" AND NOT (title:"daniel" OR title:"viviana") AND ("KFZ" OR "PKW")'
    )
    # Round trip preserves ids and structure.
    again = normalize_ast(ast_to_dict(ast))
    assert ast_to_dict(again) == ast_to_dict(ast)


def test_ids_assigned_unique_and_bad_ids_replaced() -> None:
    raw = _group(
        [
            _rule(id="dup"),
            _rule(id="dup"),
            _rule(id="bad id with spaces"),
            _rule(id="x" * 60),
            _rule(id="ok_1-2"),
        ]
    )
    ast = normalize_ast(raw)
    ids = [ast.id, *(c.id for c in ast.children)]
    assert all(i and re.match(r"^[A-Za-z0-9_-]{1,40}$", i) for i in ids)
    assert len(set(ids)) == len(ids)
    assert ast.children[0].id == "dup"
    assert ast.children[4].id == "ok_1-2"


def test_depth_over_5_rejected() -> None:
    node: dict[str, object] = _rule(value="leaf")
    # Build 6 nested groups so depth of innermost rule exceeds 5.
    for _ in range(6):
        node = _group([node])
    with pytest.raises(ValueError, match="depth"):
        normalize_ast(node)


def test_nodes_over_60_rejected() -> None:
    node = _group([_rule(value=f"v{i}") for i in range(61)])
    with pytest.raises(ValueError, match="node count"):
        normalize_ast(node)


@pytest.mark.parametrize(
    "field,op",
    [
        ("tag", "regex"),
        ("tag", "on"),
        ("ingestion_date", "contains"),
        ("document_date", "has"),
        ("title", "has"),
        ("summary", "between"),
    ],
)
def test_bad_field_operator_rejected(field: str, op: str) -> None:
    with pytest.raises(ValueError, match="Operator"):
        normalize_ast(_group([_rule(field, op, "2026-01-01")]))


def test_unknown_field_and_unknown_operator_rejected() -> None:
    with pytest.raises(ValueError, match="Invalid query AST"):
        normalize_ast(_group([_rule("body_sql", "contains", "x")]))
    with pytest.raises(ValueError, match="Invalid query AST"):
        normalize_ast(_group([_rule("title", "equals", "x")]))


@pytest.mark.parametrize(
    "bad", ["2026-13-01", "2026-02-30", "20260101", "05.01.2026", "abcd-ef-gh"]
)
def test_invalid_dates_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        normalize_ast(_group([_rule("document_date", "on", bad)]))
    with pytest.raises(ValueError):
        normalize_ast(_group([_rule("document_date", "between", bad, value2="2026-12-31")]))


def test_regex_length_and_count_limits() -> None:
    with pytest.raises(ValueError, match="Regex pattern exceeds"):
        normalize_ast(_group([_rule("title", "regex", "a" * 161)]))
    many_regex = [_rule("title", "regex", f"p{i}") for i in range(11)]
    with pytest.raises(ValueError, match="regex rules"):
        normalize_ast(_group(many_regex))
    ok = normalize_ast(_group([_rule("title", "regex", "a" * 160)]))
    assert format_query_formula(ok) == f"title:/{'a' * 160}/"


def test_value_lengths_and_blank_values() -> None:
    with pytest.raises(ValueError, match="exceeds 200"):
        normalize_ast(_group([_rule("title", "contains", "x" * 201)]))
    with pytest.raises(ValueError, match="value2 exceeds"):
        normalize_ast(_group([_rule("document_date", "between", "2026-01-01", value2="x" * 21)]))
    # Blank non-between rules are pruned cleanly during normalization.
    ast = normalize_ast(_group([_rule("title", "contains", "   "), _rule(value="OK")]))
    assert len(ast.children) == 1
    # Between with one open bound is kept.
    between = normalize_ast(_group([_rule("ingestion_date", "between", "", value2="2026-05-31")]))
    assert len(between.children) == 1
    assert format_query_formula(between) == "ingested:..2026-05-31"


def test_extra_keys_ignored_and_dates_formula() -> None:
    raw = _rule("document_date", "after", "2026-01-01", extra="ignored")
    ast = normalize_ast(_group([raw]))
    assert "extra" not in ast_to_dict(ast)["children"][0]
    assert format_query_formula(ast) == "doc_date>2026-01-01"


def test_single_child_group_precedence_parens() -> None:
    ast = normalize_ast(
        _group(
            [
                _rule("title", "contains", "a"),
                _group([_rule("any", "contains", "b"), _rule("any", "contains", "c")], "or"),
            ],
            "or",
        )
    )
    formula = format_query_formula(ast)
    assert format_query_formula(ast).count("(") == formula.count(")")
    validate_ast_bounds(ast)
    assert isinstance(ast, GroupNode)
