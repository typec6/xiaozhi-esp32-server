"""Tests for the DSH Xiaozhi LLM adapter without starting a real runtime."""
from __future__ import annotations

import pytest

from core.providers.llm.dsh.dsh import LLMProvider


def test_split_dialogue_extracts_system_and_latest_user():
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


def test_split_dialogue_handles_missing_system_and_user():
    system, user = LLMProvider._split_dialogue([
        {"role": "assistant", "content": "历史回答"},
        {"role": "user", "content": "当前问题"},
    ])
    assert system == ""
    assert user == "当前问题"


def test_provider_requires_explicit_dsh_home(monkeypatch):
    monkeypatch.delenv("DSH_HOME", raising=False)
    with pytest.raises(ValueError, match="DSH_HOME is required"):
        LLMProvider({"model_name": "deepseek-v4-flash"})
