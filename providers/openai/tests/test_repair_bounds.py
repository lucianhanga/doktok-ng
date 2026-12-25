from __future__ import annotations

import httpx
import pytest
from doktok_provider_openai.client import repair_json


def test_repair_bounds_timeout_and_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[float] = []

    def fake_post(url, *, json=None, headers=None, timeout=None):  # type: ignore[no-untyped-def]
        calls.append(float(timeout))
        raise httpx.ReadTimeout("stalled socket")

    monkeypatch.setattr("httpx.post", fake_post)
    monkeypatch.setattr("time.sleep", lambda _s: None)

    try:
        repair_json(
            api_key="k",
            base_url="https://api.openai.com/v1",
            model="m",
            broken="{bad",
            shape_hint='{"a": []}',
            timeout=120.0,
        )
        raise AssertionError("expected repair timeout to raise")
    except Exception:
        pass

    # At most 2 attempts (1 retry), each timeout capped at <= 45s.
    assert len(calls) <= 2, f"too many repair attempts on socket timeout: {len(calls)}"
    assert all(t <= 45.0 for t in calls)
