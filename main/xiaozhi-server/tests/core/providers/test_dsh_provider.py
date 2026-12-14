"""Unit tests for the DSH provider adapter; no DSH runtime is launched."""
from __future__ import annotations

import sys
import types

import pytest

from core.providers.llm.dsh.dsh import LLMProvider


def test_split_dialogue_extracts_latest_user_and_system():
    system, user = LLMProvider._split_dialogue([
        {"role": "system", "content": "你是小智语音助手"},
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "你好！"},
        {"role": "user", "content": [{"type": "text", "text": "打开浏览器"}]},
    ])
    assert system == "你是小智语音助手"
    assert user == "打开浏览器"


def test_content_to_text_handles_structured_payload():
    assert LLMProvider._content_to_text({"speaker": "user", "text": "hello"}) == (
        '{"speaker": "user", "text": "hello"}'
    )


def test_extracts_committed_stream_text_chunks():
    notification = types.SimpleNamespace(
        method="session.event",
        payload={
            "event": {
                "type": "assistant/message",
                "data": {
                    "stream": [
                        {"type": "text-chunks", "texts": ["你好", "，世界"]},
                        {"type": "chunk", "chunk": {"type": "text-delta", "text": "!"}},
                        {"type": "chunk", "chunk": {"type": "finish"}},
                    ]
                },
            }
        },
    )
    assert LLMProvider._extract_text_chunks(notification) == ["你好", "，世界", "!"]


def test_ignores_non_assistant_notifications():
    notification = types.SimpleNamespace(
        method="session.event",
        payload={"event": {"type": "tool/result", "data": {}}},
    )
    assert LLMProvider._extract_text_chunks(notification) == []


def test_session_id_is_namespaced():
    assert LLMProvider._session_id("device-session-1") == "xiaozhi-device-session-1"
    with pytest.raises(ValueError):
        LLMProvider._session_id("")


def test_provider_requires_explicit_dsh_home(monkeypatch):
    monkeypatch.delenv("DSH_HOME", raising=False)
    with pytest.raises(ValueError, match="DSH_HOME is required"):
        LLMProvider({"model_name": "deepseek-v4-flash"})


def test_provider_uses_public_sdk_constructor_and_session_run(monkeypatch, tmp_path):
    calls = {}

    class FakeResult:
        finish_reason = "completed"
        final_response = "你好"

    class FakeSession:
        def run(self, prompt, on_notification=None):
            calls["prompt"] = prompt
            calls["notification_callback"] = on_notification
            return FakeResult()

    class FakeHarness:
        def __init__(self, **kwargs):
            calls["constructor"] = kwargs

        def run(self, prompt, *, session_id, on_notification=None):
            calls["run_session_id"] = session_id
            calls["run_prompt"] = prompt
            calls["callback"] = on_notification
            return FakeResult()

        def close(self):
            calls["closed"] = True

    monkeypatch.setitem(
        sys.modules,
        "deepseek_harness",
        types.SimpleNamespace(DeepSeekHarness=FakeHarness),
    )
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "dsh-home"))
    provider = LLMProvider({
        "workspace": str(tmp_path / "workspace"),
        "profile": "sdk",
        "provider": "deepseek-official",
        "model_name": "deepseek-v4-flash",
    })
    try:
        result = list(provider.response(
            "session-123",
            [
                {"role": "system", "content": "你是语音助手"},
                {"role": "user", "content": "你好"},
            ],
        ))
        assert result == ["你好"]
        assert calls["constructor"]["dsh_home"] == str(tmp_path / "dsh-home")
        assert calls["constructor"]["cwd"] == str(tmp_path / "workspace")
        assert calls["run_session_id"] == "xiaozhi-session-123"
        assert "你是语音助手" in calls["run_prompt"]
    finally:
        provider.close()
    assert calls["closed"] is True

def test_release_session_drops_only_adapter_state():
    provider = LLMProvider.__new__(LLMProvider)
    provider._pool_key = ("test-pool",)
    provider._sessions = {"xiaozhi-one": "xiaozhi-one", "xiaozhi-two": "xiaozhi-two"}
    lock = LLMProvider._get_session_lock(provider._pool_key, "xiaozhi-one")
    assert lock is not None
    provider.release_session("one")
    assert "xiaozhi-one" not in provider._sessions
    assert "xiaozhi-two" in provider._sessions
    assert (provider._pool_key, "xiaozhi-one") not in LLMProvider._session_locks
