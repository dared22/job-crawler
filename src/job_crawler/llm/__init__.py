"""OpenAI-compatible structured LLM client implementations."""

from __future__ import annotations

from job_crawler.llm.openai_client import (
    DEFAULT_OPENAI_BASE_URL,
    LLMAuthenticationError,
    LLMError,
    LLMResponseError,
    OpenAICompatClient,
    extract_json_object,
    strip_url_userinfo,
)

__all__ = [
    "DEFAULT_OPENAI_BASE_URL",
    "LLMAuthenticationError",
    "LLMError",
    "LLMResponseError",
    "OpenAICompatClient",
    "extract_json_object",
    "strip_url_userinfo",
]
