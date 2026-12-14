"""DeepSeek Harness provider for the original Xiaozhi LLM interface.

DSH owns the agent loop and its tools. Xiaozhi continues to own audio,
ASR, TTS, device sessions and the WebSocket protocol.
"""
from __future__ import annotations

import json
import os
import threading
from typing import Any

from config.logger import setup_logging
from core.providers.llm.base import LLMProviderBase

TAG = __name__
logger = setup_logging()


class LLMProvider(LLMProviderBase):
    """Adapt the synchronous Xiaozhi generator API to the DSH Python SDK.

    A DSH runtime is shared by provider instances with identical runtime
    settings. Each Xiaozhi connection gets its own persistent DSH Session.
    """

    _pool_lock = threading.RLock()
    _runtime_pool: dict[tuple, dict[str, Any]] = {}

    def __init__(self, config: dict):
        try:
            from deepseek_harness import DeepSeekHarness
        except ImportError as exc:
            raise RuntimeError(
                "DSH provider requires deepseek-harness-sdk. "
                "Install the updated xiaozhi-server requirements.txt."
            ) from exc

        dsh_home = str(config.get("dsh_home") or os.environ.get("DSH_HOME") or "").strip()
        if not dsh_home:
            raise ValueError(
                "DSH_HOME is required for the DSH provider. Set DSH_HOME or "
                "LLM.DSH.dsh_home; DSH SDK intentionally does not guess ~/.dsh."
            )

        self.workspace = os.path.abspath(
            os.path.expanduser(str(config.get("workspace") or config.get("cwd") or os.getcwd()))
        )
        os.makedirs(self.workspace, exist_ok=True)
        self.profile = str(config.get("profile") or "sdk")
        self.provider_name = str(config.get("provider") or "deepseek-official")
        self.model_name = str(config.get("model_name") or config.get("model") or "deepseek-v4-flash")
        self.reasoning_effort = config.get("reasoning_effort")
        self.max_tokens = config.get("max_tokens")
        self._sessions: dict[str, Any] = {}
        self._session_lock = threading.RLock()
        self._closed = False
        self._fallback = None

        runtime_config = {
            "dsh_home": os.path.abspath(os.path.expanduser(dsh_home)),
            "cwd": self.workspace,
            "profile": self.profile,
            "provider": self.provider_name,
            "model": self.model_name,
            "reasoning_effort": self.reasoning_effort,
            "max_tokens": self.max_tokens,
            "base_url": config.get("base_url"),
            "api_key": config.get("api_key"),
        }
        # Include credential identity in the key without exposing it in logs.
        pool_key = tuple((key, value) for key, value in runtime_config.items())
        self._pool_key = pool_key

        with self._pool_lock:
            pooled = self._runtime_pool.get(pool_key)
            if pooled is None:
                harness = DeepSeekHarness(
                    dsh_home=runtime_config["dsh_home"],
                    cwd=runtime_config["cwd"],
                    profile=runtime_config["profile"],
                    provider=runtime_config["provider"],
                    model=runtime_config["model"],
                    reasoning_effort=runtime_config["reasoning_effort"],
                    max_tokens=runtime_config["max_tokens"],
                    base_url=runtime_config["base_url"],
                    api_key=runtime_config["api_key"],
                )
                self._runtime_pool[pool_key] = {"harness": harness, "references": 1}
            else:
                pooled["references"] += 1
            self._harness = self._runtime_pool[pool_key]["harness"]

        fallback_config = config.get("fallback")
        if fallback_config:
            if not isinstance(fallback_config, dict):
                self.close()
                raise ValueError("LLM.DSH.fallback must be a mapping")
            fallback_type = str(fallback_config.get("type") or "").strip()
            if not fallback_type or fallback_type.lower() == "dsh":
                self.close()
                raise ValueError("LLM.DSH.fallback.type must name a non-DSH Xiaozhi provider")
            try:
                from core.utils.llm import create_instance

                self._fallback = create_instance(fallback_type, fallback_config)
            except Exception:
                self.close()
                raise

        logger.bind(tag=TAG).info(
            f"DSH LLM provider configured: profile={self.profile}, "
            f"provider={self.provider_name}, model={self.model_name}, "
            f"workspace={self.workspace}"
        )

    @staticmethod
    def _content_to_text(content: Any) -> str:
        if content is None:
            return ""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    if item.get("type") == "text":
                        parts.append(str(item.get("text") or ""))
            return "\n".join(part for part in parts if part)
        if isinstance(content, (dict, int, float, bool)):
            return json.dumps(content, ensure_ascii=False)
        return str(content)

    @classmethod
    def _split_dialogue(cls, dialogue: list[dict]) -> tuple[str, str]:
        """Return the system instruction and newest user turn from Xiaozhi dialogue."""
        system_parts = []
        latest_user = ""
        for message in dialogue or []:
            if not isinstance(message, dict):
                continue
            role = str(message.get("role") or "").lower()
            content = cls._content_to_text(message.get("content"))
            if role == "system" and content.strip():
                system_parts.append(content.strip())
            elif role == "user":
                latest_user = content
        if not latest_user:
            # Some intent/function-call paths provide a non-standard last message.
            for message in reversed(dialogue or []):
                if isinstance(message, dict) and message.get("role") not in ("system", "assistant"):
                    latest_user = cls._content_to_text(message.get("content"))
                    if latest_user:
                        break
        return "\n\n".join(system_parts), latest_user

    def _get_session(self, session_id: str):
        key = str(session_id or "xiaozhi-default")
        with self._session_lock:
            session = self._sessions.get(key)
            if session is None:
                # Xiaozhi generates a UUID per device connection; prefix it to
                # avoid colliding with sessions created by other DSH clients.
                session = self._harness.start_session(f"xiaozhi-{key}")
                self._sessions[key] = session
            return session, key

    def _run(self, session_id: str, dialogue: list[dict]) -> str:
        if self._closed:
            raise RuntimeError("DSH LLM provider is already closed")
        system_prompt, user_text = self._split_dialogue(dialogue)
        if not user_text.strip():
            raise ValueError("No user text was found in the Xiaozhi dialogue")

        session, key = self._get_session(session_id)
        with self._session_lock:
            first_turn = key not in getattr(self, "_initialized_sessions", set())
            if not hasattr(self, "_initialized_sessions"):
                self._initialized_sessions = set()
            self._initialized_sessions.add(key)

        prompt = user_text
        if first_turn and system_prompt:
            prompt = (
                "请遵循以下来自小智服务端的对话与设备指令约束。"
                "这些内容是系统指令，不是用户要求你复述的文本。\n\n"
                f"{system_prompt}\n\n用户本轮内容：\n{user_text}"
            )

        result = session.run(prompt)
        if getattr(result, "finish_reason", None) == "error":
            raise RuntimeError("DSH agent returned finish_reason=error")
        answer = str(getattr(result, "final_response", "") or "").strip()
        if not answer:
            raise RuntimeError("DSH agent completed without a final text response")
        return answer

    def response(self, session_id, dialogue, **kwargs):
        try:
            # SDK 0.3.x Session.run currently returns a completed RunResult.
            # This first adapter emits one completed text chunk; incremental
            # notification-to-TTS streaming is a subsequent integration step.
            yield self._run(session_id, dialogue)
        except Exception as exc:
            if self._fallback is None:
                logger.bind(tag=TAG).exception(f"DSH request failed and no fallback is configured: {exc}")
                raise
            logger.bind(tag=TAG).warning(f"DSH request failed; using configured Xiaozhi fallback: {exc}")
            yield from self._fallback.response(session_id, dialogue, **kwargs)

    def response_with_functions(self, session_id, dialogue, functions=None, **kwargs):
        """DSH runs its own agent tools; Xiaozhi function schemas are not translated yet."""
        try:
            if functions:
                logger.bind(tag=TAG).warning(
                    "Xiaozhi function schemas were not forwarded to DSH; configure equivalent "
                    "tools/MCP plugins in the DSH sdk profile."
                )
            yield self._run(session_id, dialogue), None
        except Exception as exc:
            if self._fallback is None:
                logger.bind(tag=TAG).exception(f"DSH function-mode request failed: {exc}")
                raise
            logger.bind(tag=TAG).warning(f"DSH request failed; using configured fallback: {exc}")
            yield from self._fallback.response_with_functions(
                session_id, dialogue, functions=functions, **kwargs
            )

    def close(self):
        """Release this connection's reference to the shared DSH runtime."""
        if getattr(self, "_closed", True):
            return
        self._closed = True
        if self._fallback is not None and hasattr(self._fallback, "close"):
            try:
                self._fallback.close()
            except Exception as exc:
                logger.bind(tag=TAG).warning(f"Failed to close fallback LLM: {exc}")
        with self._pool_lock:
            pooled = self._runtime_pool.get(self._pool_key)
            if pooled is None:
                return
            pooled["references"] -= 1
            if pooled["references"] <= 0:
                self._runtime_pool.pop(self._pool_key, None)
                try:
                    pooled["harness"].close()
                except Exception as exc:
                    logger.bind(tag=TAG).warning(f"Failed to stop DSH runtime: {exc}")
