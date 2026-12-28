"""Regression tests for #1215 summary watermark and truncation integrity."""

from __future__ import annotations

from typing import cast

from doktok_contracts.ports import ChatModelProvider, ChatThreadRepository
from doktok_contracts.schemas import ChatTurn
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.chat.summary import fold_summary, prepare_context


class _FoldModel:
    def __init__(self, *, fail: bool = False, summary: str = "FOLDED") -> None:
        self.fail = fail
        self.summary = summary
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError("fold model unavailable")
        return self.summary


def _turns(n: int) -> list[ChatTurn]:
    out: list[ChatTurn] = []
    for i in range(n):
        out.append(ChatTurn(role="user", content=f"q{i}"))
        out.append(ChatTurn(role="assistant", content=f"a{i}"))
    return out


def test_fold_summary_reports_failure_without_raising() -> None:
    overflow = [ChatTurn(role="user", content="hi")]
    assert fold_summary("prev", overflow, cast(ChatModelProvider, _FoldModel(fail=True))) is None
    blank = _FoldModel(summary="   ")
    assert fold_summary("prev", overflow, cast(ChatModelProvider, blank)) is None
    assert fold_summary("prev", [], cast(ChatModelProvider, blank)) == "prev"


def test_failed_fold_keeps_watermark_and_next_turn_folds_skipped_messages() -> None:
    repo = InMemoryChatThreadRepository()
    repo.update_summary("t", "th1", "S0", 4)
    model = _FoldModel(fail=True)
    history = _turns(10)  # 20 turns, keep_recent=4 -> cutoff 16, overflow history[4:16]

    out1 = prepare_context(
        cast(ChatThreadRepository, repo),
        cast(ChatModelProvider, model),
        "t",
        "th1",
        history,
        keep_recent=4,
    )
    assert repo.get_summary("t", "th1") == ("S0", 4)
    contents1 = [t.content for t in out1]
    assert "S0" in out1[0].content
    assert history[4].content in contents1 and history[15].content in contents1

    next_model = _FoldModel(fail=False, summary="S1")
    longer_history = [
        *history,
        ChatTurn(role="user", content="q10"),
        ChatTurn(role="assistant", content="a10"),
    ]
    out2 = prepare_context(
        cast(ChatThreadRepository, repo),
        cast(ChatModelProvider, next_model),
        "t",
        "th1",
        longer_history,
        keep_recent=4,
    )
    summary, through = repo.get_summary("t", "th1")
    assert (summary, through) == ("S1", len(longer_history) - 4)
    assert len(next_model.prompts) == 1
    prompt = next_model.prompts[0]
    for skipped in history[4:16]:
        assert skipped.content in prompt
    assert out2[0].role == "system" and "S1" in out2[0].content


def test_prepare_context_guards_watermark_above_cutoff() -> None:
    repo = InMemoryChatThreadRepository()
    repo.update_summary("t", "th1", "STALE FUTURE SUMMARY", 12)
    model = _FoldModel(summary="REBUILT")
    history = _turns(4)  # 8 turns, keep_recent=4 -> cutoff 4 < through 12

    out = prepare_context(
        cast(ChatThreadRepository, repo),
        cast(ChatModelProvider, model),
        "t",
        "th1",
        history,
        keep_recent=4,
    )
    summary, through = repo.get_summary("t", "th1")
    assert (summary, through) == ("REBUILT", 4)
    assert model.prompts and "q0" in model.prompts[0]
    assert all("STALE FUTURE SUMMARY" not in t.content for t in out)


def test_inmemory_truncate_resets_summary_and_prepare_context_refolds() -> None:
    repo = InMemoryChatThreadRepository()
    t = repo.create_thread("t")
    for i in range(16):
        role = "user" if i % 2 == 0 else "assistant"
        repo.append_message("t", t.id, role, f"m{i}")
    repo.update_summary("t", t.id, "SUMMARY OF DELETED TURNS", 12)
    msgs = repo.get_messages("t", t.id)
    assert repo.delete_messages_from("t", t.id, msgs[6].id) == 10
    assert repo.get_summary("t", t.id) == ("", 0)

    for i in range(6):
        repo.append_message("t", t.id, "user", f"new-q{i}")
        repo.append_message("t", t.id, "assistant", f"new-a{i}")
    retained = [ChatTurn(role=m.role, content=m.content) for m in repo.get_messages("t", t.id)]
    model = _FoldModel(summary="REFOLDED RETAINED")
    out = prepare_context(
        cast(ChatThreadRepository, repo),
        cast(ChatModelProvider, model),
        "t",
        t.id,
        retained,
        keep_recent=8,
    )
    assert repo.get_summary("t", t.id) == ("REFOLDED RETAINED", len(retained) - 8)
    assert model.prompts and "m0" in model.prompts[0]
    assert "new-q5" in [turn.content for turn in out]
    assert all("SUMMARY OF DELETED TURNS" not in turn.content for turn in out)
