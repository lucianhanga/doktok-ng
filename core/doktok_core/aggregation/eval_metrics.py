"""AGGBench-style pure evaluation metrics for exact corpus aggregate queries.

ACE = mean absolute count error ``mean(|ŷ - y|)``.
NACE = mean absolute count error normalized per item by ``max(y, 1)`` (0-safe denominator).
Set metrics = precision, recall and F1 over document-id sets.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence


def _as_lists(
    predicted: Sequence[int] | int, actual: Sequence[int] | int
) -> tuple[list[int], list[int]]:
    p = [predicted] if isinstance(predicted, int) else list(predicted)
    a = [actual] if isinstance(actual, int) else list(actual)
    if len(p) != len(a):
        raise ValueError(f"length mismatch: predicted={len(p)} actual={len(a)}")
    return p, a


def ace(predicted: Sequence[int] | int, actual: Sequence[int] | int) -> float:
    p, a = _as_lists(predicted, actual)
    if not p:
        return 0.0
    return sum(abs(pi - ai) for pi, ai in zip(p, a, strict=True)) / len(p)


def nace(predicted: Sequence[int] | int, actual: Sequence[int] | int) -> float:
    p, a = _as_lists(predicted, actual)
    if not p:
        return 0.0
    return sum(abs(pi - ai) / max(ai, 1) for pi, ai in zip(p, a, strict=True)) / len(p)


def set_scores(
    predicted_ids: Iterable[str], actual_ids: Iterable[str]
) -> tuple[float, float, float]:
    pred = set(predicted_ids)
    gold = set(actual_ids)
    if not pred and not gold:
        return 1.0, 1.0, 1.0
    tp = len(pred & gold)
    precision = tp / len(pred) if pred else 0.0
    recall = tp / len(gold) if gold else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return precision, recall, f1
