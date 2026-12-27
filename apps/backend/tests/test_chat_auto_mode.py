from doktok_api.routers.chat import normalize_chat_mode


def test_normalize_chat_mode_accepts_auto_and_preserves_levels() -> None:
    assert normalize_chat_mode("auto") == "auto"
    assert normalize_chat_mode("quick") == "quick"
    assert normalize_chat_mode("deep") == "deep"
    assert normalize_chat_mode("agentic") == "agentic"
    assert normalize_chat_mode("agent") == "agentic"
    assert normalize_chat_mode("classic") == "deep"


def test_auto_answer_language_autodetects_typed_and_honors_voice_flag() -> None:
    from doktok_api.routers.chat import _auto_answer_language
    from doktok_contracts.schemas import ChatRequest

    assert (
        _auto_answer_language(
            ChatRequest(question="Wann wurde Viviana eingebürgert?"),
            "Wann wurde Viviana eingebürgert?",
        )
        == "de"
    )
    assert (
        _auto_answer_language(
            ChatRequest(question="Când a devenit Viviana cetățean german?"),
            "Când a devenit Viviana cetățean german?",
        )
        == "ro"
    )
    assert (
        _auto_answer_language(
            ChatRequest(question="When did Viviana become a German citizen?"),
            "When did Viviana become a German citizen?",
        )
        == "en"
    )
    # Spoken question with chosen RO flag overrides text auto-detection.
    assert (
        _auto_answer_language(
            ChatRequest(question="Wann wurde sie eingebürgert?", query_language="ro"),
            "Wann wurde sie eingebürgert?",
        )
        == "ro"
    )
