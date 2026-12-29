"""Unit tests for get_doc_gate_model registry guard (#1306)."""

from __future__ import annotations

from types import SimpleNamespace

from doktok_api.dependencies import get_doc_gate_model
from doktok_contracts.ports import ChatModelProvider
from doktok_core.registry import build_registry
from starlette.requests import Request


class _FakeChat:
    def complete(self, prompt: str) -> str:
        return "{}"


def _req(registry: object, settings: object) -> Request:
    scope = {
        "type": "http",
        "app": SimpleNamespace(state=SimpleNamespace(registry=registry, settings=settings)),
        "headers": [],
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "server": ("test", 80),
        "client": ("test", 50000),
        "scheme": "http",
    }
    return Request(scope)


def test_get_doc_gate_model_returns_none_for_injected_fake_model_and_none_settings() -> None:
    registry = build_registry()
    registry.register(ChatModelProvider, _FakeChat())  # type: ignore[type-abstract]
    req = _req(registry, SimpleNamespace())
    assert get_doc_gate_model(req) is None
