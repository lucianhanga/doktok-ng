"""Conversational Search Boolean query AST (Epic #1258, #1259).

Pure Pydantic schema, structural validation/bounds, deterministic node-id normalization, and
human-readable formula formatting. Shared by the FastAPI router and the parameterized Postgres
compiler; no I/O and no infrastructure imports live here.

Boundary semantics (matching the approved V2 mockup):
- ``after`` is strict (``> value``) and ``before`` is strict (``< value``) on calendar dates.
- ``between`` bounds are inclusive calendar days; blank ``value`` or ``value2`` is an open bound.
- ``ingestion_date`` compares ``COALESCE(ingested_at, created_at)`` timestamps on whole-day bounds.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

FieldName = Literal["any", "title", "summary", "entity", "tag", "ingestion_date", "document_date"]
OperatorName = Literal[
    "contains", "not_contains", "regex", "has", "between", "on", "before", "after"
]

TEXT_FIELDS = frozenset({"any", "title", "summary", "entity"})
TAG_FIELDS = frozenset({"tag"})
DATE_FIELDS = frozenset({"ingestion_date", "document_date"})

TEXT_OPERATORS = frozenset({"contains", "not_contains", "regex"})
TAG_OPERATORS = frozenset({"has", "contains", "not_contains"})
DATE_OPERATORS = frozenset({"between", "on", "before", "after"})

ALLOWED_OPERATORS: dict[str, frozenset[str]] = {
    **dict.fromkeys(TEXT_FIELDS, TEXT_OPERATORS),
    **dict.fromkeys(TAG_FIELDS, TAG_OPERATORS),
    **dict.fromkeys(DATE_FIELDS, DATE_OPERATORS),
}

MAX_DEPTH = 5
MAX_NODES = 60
MAX_VALUE_CHARS = 200
MAX_VALUE2_CHARS = 20
MAX_REGEX_CHARS = 160
MAX_REGEX_RULES = 10

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class RuleNode(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    kind: Literal["rule"] = "rule"
    id: str | None = None
    field: FieldName
    operator: OperatorName
    value: str = ""
    value2: str | None = None


class GroupNode(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    kind: Literal["group"] = "group"
    id: str | None = None
    combinator: Literal["and", "or"] = "and"
    not_: bool = Field(default=False, alias="not")
    children: list[AstNode] = Field(default_factory=list)


type AstNode = Annotated[GroupNode | RuleNode, Field(discriminator="kind")]
GroupNode.model_rebuild()

AST_ADAPTER: TypeAdapter[AstNode] = TypeAdapter(AstNode)


def ast_to_dict(node: AstNode) -> dict[str, Any]:
    """Serialize a node back to its wire JSON shape (``not`` key, omitted ``None`` optionals)."""
    out: dict[str, Any] = node.model_dump(by_alias=True, exclude_none=True)
    return out


def parse_ast(raw: Any) -> AstNode:
    """Parse incoming JSON into the discriminated AST union (raises ValueError on schema error)."""
    try:
        return AST_ADAPTER.validate_python(raw)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {"msg": "invalid AST"}
        loc = ".".join(str(p) for p in first.get("loc", ()))
        raise ValueError(f"Invalid query AST ({loc}: {first.get('msg', 'schema error')})") from exc


def is_date_field(field: str) -> bool:
    return field in DATE_FIELDS


def is_rule_active(rule: RuleNode) -> bool:
    """Whether a leaf rule carries enough value to filter documents (blank rules are pruned)."""
    if rule.operator == "between":
        return bool(rule.value.strip() or (rule.value2 or "").strip())
    return bool(rule.value.strip())


def has_active_content(node: AstNode) -> bool:
    if isinstance(node, RuleNode):
        return is_rule_active(node)
    return any(has_active_content(ch) for ch in node.children)


def _validate_date_str(raw: str, label: str) -> None:
    if not _DATE_RE.match(raw):
        raise ValueError(f"{label} must be an ISO YYYY-MM-DD date")
    try:
        date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{label} is not a real calendar date") from exc


def _validate_rule(rule: RuleNode) -> None:
    allowed = ALLOWED_OPERATORS.get(rule.field, frozenset())
    if rule.operator not in allowed:
        raise ValueError(f"Operator '{rule.operator}' is not allowed on field '{rule.field}'")
    if len(rule.value) > MAX_VALUE_CHARS:
        raise ValueError(f"Rule value exceeds {MAX_VALUE_CHARS} characters")
    value2 = rule.value2 or ""
    if len(value2) > MAX_VALUE2_CHARS:
        raise ValueError(f"Rule value2 exceeds {MAX_VALUE2_CHARS} characters")
    if rule.operator == "regex" and len(rule.value) > MAX_REGEX_CHARS:
        raise ValueError(f"Regex pattern exceeds {MAX_REGEX_CHARS} characters")

    if rule.field in DATE_FIELDS:
        if rule.operator == "between":
            if rule.value.strip():
                _validate_date_str(rule.value.strip(), "From date")
            if value2.strip():
                _validate_date_str(value2.strip(), "To date")
        elif rule.value.strip():
            _validate_date_str(rule.value.strip(), "Date")


def validate_ast_bounds(
    node: AstNode, *, max_depth: int = MAX_DEPTH, max_nodes: int = MAX_NODES
) -> None:
    """Raise ``ValueError`` on bound, field/operator, value-size, or date-format violations."""
    count = 0
    regex_count = 0

    def _walk(current: AstNode, depth: int) -> None:
        nonlocal count, regex_count
        if depth > max_depth:
            raise ValueError(f"Query exceeds maximum nesting depth of {max_depth}")
        count += 1
        if count > max_nodes:
            raise ValueError(f"Query exceeds maximum node count of {max_nodes}")
        if isinstance(current, RuleNode):
            _validate_rule(current)
            if not is_rule_active(current):
                raise ValueError("Rule value must not be blank")
            if current.operator == "regex":
                regex_count += 1
                if regex_count > MAX_REGEX_RULES:
                    raise ValueError(f"Query allows at most {MAX_REGEX_RULES} regex rules")
        else:
            for child in current.children:
                _walk(child, depth + 1)

    _walk(node, 1)


def _prune_inactive(node: AstNode) -> AstNode | None:
    if isinstance(node, RuleNode):
        if not is_rule_active(node):
            return None
        value = node.value if node.operator == "regex" else node.value.strip()
        return node.model_copy(
            update={"value": value, "value2": (node.value2 or "").strip() or None}
        )
    children = [c for ch in node.children if (c := _prune_inactive(ch)) is not None]
    return node.model_copy(update={"children": children})


def normalize_ast_ids(node: AstNode) -> AstNode:
    """Ensure unique short ``id`` on every node, preserving clean incoming unique ids."""
    reserved: set[str] = set()

    def _collect(n: AstNode) -> None:
        if n.id and _ID_RE.match(n.id):
            reserved.add(n.id)
        if isinstance(n, GroupNode):
            for ch in n.children:
                _collect(ch)

    _collect(node)
    used: set[str] = set()
    counters = {"r": 0, "g": 0}

    def _next_id(kind: str) -> str:
        prefix = "g" if kind == "group" else "r"
        while True:
            counters[prefix] += 1
            candidate = f"{prefix}{counters[prefix]}"
            if candidate not in used and candidate not in reserved:
                return candidate

    def _assign(n: AstNode) -> AstNode:
        node_id = n.id if n.id and _ID_RE.match(n.id) and n.id not in used else _next_id(n.kind)
        used.add(node_id)
        if isinstance(n, GroupNode):
            return n.model_copy(
                update={"id": node_id, "children": [_assign(ch) for ch in n.children]}
            )
        return n.model_copy(update={"id": node_id})

    return _assign(node)


def normalize_ast(raw: Any) -> GroupNode:
    """Parse, pre-validate field/op & sizes, prune blank rules, wrap root group, normalize ids."""
    parsed = parse_ast(raw)
    _validate_field_op_only(parsed)
    empty = GroupNode.model_validate(
        {"kind": "group", "combinator": "and", "not": False, "children": []}
    )
    pruned = _prune_inactive(parsed)
    if pruned is None:
        pruned = empty
    if not isinstance(pruned, GroupNode):
        pruned = empty.model_copy(update={"children": [pruned]})
    normalized = normalize_ast_ids(pruned)
    assert isinstance(normalized, GroupNode)
    validate_ast_bounds(normalized)
    return normalized


def _validate_field_op_only(node: AstNode) -> None:
    """Field/op and size validation before pruning so bad fields on blank rules still fail."""
    if isinstance(node, RuleNode):
        _validate_rule(node)
        return
    for child in node.children:
        _validate_field_op_only(child)


def _escape_quote(text: str) -> str:
    return text.replace('"', '\\"')


def _quote_val(text: str) -> str:
    if re.search(r'[\s:"]', text):
        return '"' + _escape_quote(text) + '"'
    return text


def _format_rule(rule: RuleNode) -> str:
    val = rule.value.strip()
    val2 = (rule.value2 or "").strip()
    if rule.field == "tag":
        if rule.operator == "has":
            return f"tag:{_quote_val(val)}"
        if rule.operator == "not_contains":
            return f'NOT tag~"{_escape_quote(val)}"'
        return f'tag~"{_escape_quote(val)}"'
    if rule.field in DATE_FIELDS:
        dp = "ingested" if rule.field == "ingestion_date" else "doc_date"
        if rule.operator == "between":
            return f"{dp}:{val}..{val2}"
        if rule.operator == "after":
            return f"{dp}>{val}"
        if rule.operator == "before":
            return f"{dp}<{val}"
        return f"{dp}:{val}"
    prefix = "" if rule.field == "any" else f"{rule.field}:"
    if rule.operator == "regex":
        return f"{prefix}/{rule.value}/"
    if rule.operator == "not_contains":
        return f'NOT {prefix}"{_escape_quote(val)}"'
    return f'{prefix}"{_escape_quote(val)}"'


def format_query_formula(node: AstNode) -> str:
    """Compact human-readable Boolean formula matching the V2 mockup style."""
    if isinstance(node, RuleNode):
        return _format_rule(node) if is_rule_active(node) else "*"
    active_kids = [ch for ch in node.children if has_active_content(ch)]
    if not active_kids:
        return "NOT (*)" if node.not_ else "*"
    comb = " OR " if node.combinator == "or" else " AND "
    parts: list[str] = []
    for kid in active_kids:
        sub = format_query_formula(kid)
        if isinstance(kid, GroupNode) and not kid.not_:
            sub_kids = [c for c in kid.children if has_active_content(c)]
            if len(sub_kids) > 1 or kid.combinator != node.combinator:
                sub = f"({sub})"
        parts.append(sub)
    inner = comb.join(parts)
    return f"NOT ({inner})" if node.not_ else inner
