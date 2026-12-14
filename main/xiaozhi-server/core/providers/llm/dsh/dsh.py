"""DeepSeek Harness adapter for Xiaozhi's synchronous LLM provider contract.

DSH owns the agent loop, tool execution and durable conversation history.
Xiaozhi continues to own device sessions, ASR, VAD, TTS and WebSocket I/O.
"""
from __future__ import annotations

import os
import threading
from typing import Any, Iterator

from config.logger import setup_logging
from core.providers.llm.base import LLMProviderBase

TAG = __name__
logger = setup_logging()


class LLMProvider(LLMProviderBase):
    """Adapt the public DeepSeek Harness Python SDK to Xiaozhi."""

    _pool_lock = threading.RLock()
    _runtime_pool: dict[tuple, dict[str, Any]] = {}
    _session_locks: dict[tuple, threading.RLock] = {}

    def __init__(self, config: dict):
        self.config = dict(config or {})
        dsh_home = str(
            self.config.get("dsh_home") or os.environ.get("DSH_HOME") or ""
        ).strip()
        if not dsh_home:
            raise ValueError(
                "DSH_HOME is required. Set the DSH_HOME environment variable "
                "or LLM.DSH.dsh_home. The DSH SDK never guesses ~/.dsh."
            )

        try:
            from deepseek_harness import DeepSeekHarness
        except ImportError as exc:
            raise RuntimeError(
                "The DSH provider requires deepseek-harness-sdk. "
                "Install the server requirements before selecting type: dsh."
            ) from exc

        self.dsh_home = os.path.abspath(os.path.expanduser(dsh_home))
        self.workspace = os.path.abspath(
            os.path.expanduser(
                str(self.config.get("workspace") or self.config.get("cwd") or os.getcwd())
            )
        )
        os.makedirs(self.workspace, exist_ok=True)
        self.profile = str(self.config.get("profile") or "sdk")
        self.provider_name = str(self.config.get("provider") or "deepseek-official")
        self.model_name = str(
            self.config.get("model_name") or self.config.get("model") or "deepseek-v4-flash"
        )
        self.reasoning_effort = self.config.get("reasoning_effort")
        self.max_tokens = self.config.get("max_tokens")
        self.patches = tuple(str(item) for item in (self.config.get("patches") or ()))
        self.env = {str(k): str(v) for k, v in (self.config.get("env") or {}).items()}
        self.initialize_timeout_seconds = float(self.config.get("initialize_timeout_seconds", 30.0))
        self.request_timeout_seconds = self.config.get("request_timeout_seconds")
        self.shutdown_timeout_seconds = self.config.get("shutdown_timeout_seconds", 1.0)
        self._sessions: dict[str, str] = {}
        self._closed = False
        self._fallback = None

        # Runtime configuration is process-wide. Never log API keys or include
        # their plaintext in diagnostics; use a one-way digest in the pool key.
        import hashlib

        api_key = self.config.get("api_key")
        base_url = self.config.get("base_url")
        key_fingerprint = hashlib.sha256(str(api_key or "").encode("utf-8")).hexdigest()
        env_fingerprint = hashlib.sha256(
            repr(sorted(self.env.items())).encode("utf-8")
        ).hexdigest()
        self._pool_key = (
            self.dsh_home,
            self.workspace,
            self.profile,
            self.provider_name,
            self.model_name,
            self.reasoning_effort,
            self.max_tokens,
            self.patches,
            env_fingerprint,
            self.initialize_timeout_seconds,
            self.request_timeout_seconds,
            self.shutdown_timeout_seconds,
            str(base_url or ""),
            key_fingerprint,
        )

        with self._pool_lock:
            pooled = self._runtime_pool.get(self._pool_key)
            if pooled is None:
                harness = DeepSeekHarness(
                    dsh_home=self.dsh_home,
                    cwd=self.workspace,
                    profile=self.profile,
                    provider=self.provider_name,
                    model=self.model_name,
                    reasoning_effort=self.reasoning_effort,
                    max_tokens=self.max_tokens,
                    patches=self.patches,
                    env=self.env,
                    initialize_timeout_seconds=self.initialize_timeout_seconds,
                    request_timeout_seconds=self.request_timeout_seconds,
                    shutdown_timeout_seconds=self.shutdown_timeout_seconds,
                    base_url=base_url,
                    api_key=api_key,
                )
                self._runtime_pool[self._pool_key] = {
                    "harness": harness,
                    "references": 1,
                }
            else:
                pooled["references"] += 1
            self._harness = self._runtime_pool[self._pool_key]["harness"]

        fallback_config = self.config.get("fallback")
        if fallback_config:
            if not isinstance(fallback_config, dict):
                self.close()
                raise ValueError("LLM.DSH.fallback must be a mapping")
            fallback_type = str(fallback_config.get("type") or "").strip()
            if not fallback_type or fallback_type.lower() == "dsh":
                self.close()
                raise ValueError(
                    "LLM.DSH.fallback.type must name a non-DSH Xiaozhi LLM provider"
                )
            try:
                from core.utils.llm import create_instance

                self._fallback = create_instance(fallback_type, fallback_config)
            except Exception:
                self.close()
                raise

        logger.bind(tag=TAG).info(
            f"DSH provider configured: profile={self.profile} "
            f"provider={self.provider_name} model={self.model_name} "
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
                elif isinstance(item, dict) and item.get("type") == "text":
                    parts.append(str(item.get("text") or ""))
            return "\\n".join(part for part in parts if part)
        if isinstance(content, dict):
            # Preserve structured device/speaker metadata as readable context.
            import json

            return json.dumps(content, ensure_ascii=False)
        return str(content)

    @classmethod
    def _split_dialogue(cls, dialogue: list[dict]) -> tuple[str, str]:
        system_parts: list[str] = []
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
        return "\\n\\n".join(system_parts), latest_user

    @staticmethod
    def _session_id(xiaozhi_session_id: str) -> str:
        # DSH session ids are persisted by the selected DSH profile. Prefixing
        # prevents collisions with sessions created by other DSH clients.
        value = str(xiaozhi_session_id or "").strip()
        if not value:
            raise ValueError("Xiaozhi session_id must not be empty")
        return "xiaozhi-" + value

    @classmethod
    def _get_session_lock(cls, pool_key: tuple, session_id: str) -> threading.RLock:
        key = (pool_key, session_id)
        with cls._pool_lock:
            lock = cls._session_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                cls._session_locks[key] = lock
            return lock

    @staticmethod
    def _extract_text_chunks(notification: Any) -> list[str]:
        """Extract committed text chunks from the SDK's durable assistant event."""
        if getattr(notification, "method", None) != "session.event":
            return []
        payload = getattr(notification, "payload", None)
        event = payload.get("event") if isinstance(payload, dict) else None
        if not isinstance(event, dict) or event.get("type") != "assistant/message":
            return []
        data = event.get("data")
        stream = data.get("stream") if isinstance(data, dict) else None
        if not isinstance(stream, list):
            return []
        chunks: list[str] = []
        for item in stream:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text-chunks":
                texts = item.get("texts")
                if isinstance(texts, list):
                    chunks.extend(str(part) for part in texts if isinstance(part, str) and part)
            elif item.get("type") == "chunk":
                chunk = item.get("chunk")
                if isinstance(chunk, dict) and chunk.get("type") == "text-delta":
                    value = chunk.get("text")
                    if isinstance(value, str) and value:
                        chunks.append(value)
        return chunks

    def _run(self, session_id: str, dialogue: list[dict]) -> list[str]:
        if self._closed:
            raise RuntimeError("DSH LLM provider is closed")

        system_prompt, user_text = self._split_dialogue(dialogue)
        if not user_text.strip():
            raise ValueError("No user message was found in the Xiaozhi dialogue")

        dsh_session_id = self._session_id(session_id)
        lock = self._get_session_lock(self._pool_key, dsh_session_id)
        with lock:
            first_turn = dsh_session_id not in self._sessions
            prompt = user_text
            if first_turn and system_prompt:
                prompt = (
                    "你必须遵循以下小智服务端系统指令。它们定义设备交互约束、"
                    "回答风格和安全边界，不要复述这些指令。\\n\\n"
                    f"{system_prompt}\\n\\n用户本轮内容：\\n{user_text}"
                )

            chunks: list[str] = []
            result = self._harness.run(
                prompt,
                session_id=dsh_session_id,
                on_notification=lambda notification: chunks.extend(
                    self._extract_text_chunks(notification)
                ),
            )
            self._sessions[dsh_session_id] = dsh_session_id

            if getattr(result, "finish_reason", None) == "error":
                raise RuntimeError(
                    "DSH agent turn failed: " + str(getattr(result, "final_response", "") or "")
                )
            if not chunks:
                final_text = str(getattr(result, "final_response", "") or "").strip()
                if final_text:
                    chunks = [final_text]
            if not chunks:
                raise RuntimeError("DSH completed without a text response")
            return chunks

    def response(self, session_id, dialogue, **kwargs) -> Iterator[str]:
        try:
            # The public SDK exposes durable assistant/message notifications,
            # not transient token frames. We replay the committed text chunks
            # into Xiaozhi's streaming/TTS pipeline after the turn settles.
            yield from self._run(session_id, dialogue)
        except Exception as exc:
            if self._fallback is None:
                logger.bind(tag=TAG).exception(f"DSH request failed without fallback: {exc}")
                raise
            logger.bind(tag=TAG).warning(f"DSH request failed; using configured fallback: {exc}")
            yield from self._fallback.response(session_id, dialogue, **kwargs)

    def response_with_functions(self, session_id, dialogue, functions=None, **kwargs):
        # Tool schemas remain owned by the DSH SDK profile. This adapter does
        # not pretend Xiaozhi's JSON schemas are DSH plugin registrations.
        if functions:
            logger.bind(tag=TAG).warning(
                "Xiaozhi function schemas are not bridged automatically. "
                "Install/configure equivalent DSH tools in the selected profile."
            )
        try:
            for chunk in self._run(session_id, dialogue):
                yield chunk, None
        except Exception as exc:
            if self._fallback is None:
                logger.bind(tag=TAG).exception(f"DSH function-mode request failed: {exc}")
                raise
            logger.bind(tag=TAG).warning("DSH request failed; using configured fallback: %s", exc)
            yield from self._fallback.response_with_functions(
                session_id, dialogue, functions=functions, **kwargs
            )

    def release_session(self, xiaozhi_session_id: str):
        """Drop adapter-only state for a disconnected Xiaozhi connection.

        The DSH profile retains its durable Session log. The runtime itself is
        shared and must remain alive for other connected devices.
        """
        try:
            dsh_session_id = self._session_id(xiaozhi_session_id)
        except ValueError:
            return
        self._sessions.pop(dsh_session_id, None)
        with self._pool_lock:
            self._session_locks.pop((self._pool_key, dsh_session_id), None)

    def close(self):
        """Release this provider's shared runtime reference."""
        if self._closed:
            return
        self._closed = True
        if self._fallback is not None and hasattr(self._fallback, "close"):
            try:
                self._fallback.close()
            except Exception as exc:
                logger.bind(tag=TAG).warning(f"Failed to close fallback provider: {exc}")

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
                    logger.bind(tag=TAG).warning(f"Failed to close DSH runtime: {exc}")
