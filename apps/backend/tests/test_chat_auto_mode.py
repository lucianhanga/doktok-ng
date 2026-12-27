from doktok_api.routers.chat import normalize_chat_mode


def test_normalize_chat_mode_accepts_auto_and_preserves_levels() -> None:
    assert normalize_chat_mode("auto") == "auto"
    assert normalize_chat_mode("quick") == "quick"
    assert normalize_chat_mode("deep") == "deep"
    assert normalize_chat_mode("agentic") == "agentic"
    assert normalize_chat_mode("agent") == "agentic"
    assert normalize_chat_mode("classic") == "deep"
