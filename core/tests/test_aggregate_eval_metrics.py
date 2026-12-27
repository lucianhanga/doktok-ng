from __future__ import annotations

from doktok_core.aggregation.eval_metrics import ace, nace, set_scores


def test_ace_and_nace_toy_values() -> None:
    assert ace(5, 4) == 1.0
    assert nace(5, 4) == 0.25
    assert ace([5, 3], [4, 6]) == 2.0
    assert nace([5, 3], [4, 6]) == 0.375
    assert ace([4], [4]) == 0.0
    assert nace([0], [0]) == 0.0
    assert nace([2], [0]) == 2.0  # max(actual, 1) guard for zero-truth items


def test_set_scores_precision_recall_f1() -> None:
    assert set_scores({"a"}, {"a", "b"}) == (1.0, 0.5, 2 / 3)
    p, r, f1 = set_scores({"a", "b"}, {"b", "c"})
    assert (p, r) == (0.5, 0.5) and f1 == 0.5
    assert set_scores(set(), set()) == (1.0, 1.0, 1.0)
    assert set_scores({"x"}, set()) == (0.0, 0.0, 0.0)
    assert set_scores({"a"}, {"a"}) == (1.0, 1.0, 1.0)  # set semantics
