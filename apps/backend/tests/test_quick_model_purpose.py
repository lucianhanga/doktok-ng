from __future__ import annotations

from types import SimpleNamespace


def test_get_quick_model_reads_quick_not_keg(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import doktok_api.dependencies as deps

    sentinel = object()
    captured: list[object] = []

    class _Reg:
        def is_registered(self, _t):  # type: ignore[no-untyped-def]
            return False

    fake_ai = SimpleNamespace(
        quick=SimpleNamespace(provider="openai", model="gpt-6-luna"),
        keg=SimpleNamespace(provider="ollama", model="wrong-keg-model"),
    )
    monkeypatch.setattr(deps, "effective_ai_settings", lambda *a, **k: fake_ai)
    monkeypatch.setattr(deps, "require_tenant", lambda *a, **k: SimpleNamespace(tenant_id="dev"))
    monkeypatch.setattr(deps, "get_app_settings_repository", lambda *a, **k: object())

    def fake_build(request, cfg, label):  # type: ignore[no-untyped-def]
        captured.append(cfg)
        return sentinel

    monkeypatch.setattr(deps, "_build_chat_model_for_purpose", fake_build)
    req = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(registry=_Reg(), settings=SimpleNamespace())),
        headers={},
    )
    out = deps.get_quick_model(req)  # type: ignore[arg-type]
    assert out is sentinel
    assert captured[0] is fake_ai.quick
    assert captured[0].model == "gpt-6-luna"
