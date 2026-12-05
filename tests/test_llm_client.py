"""Mocked unit tests for OpenAICompatClient and strict JSON extraction."""

from __future__ import annotations

import base64
import json
import logging
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from job_crawler.config.secrets import SecretsConfig
from job_crawler.llm import (
    DEFAULT_OPENAI_BASE_URL,
    LLMAuthenticationError,
    LLMError,
    LLMResponseError,
    OpenAICompatClient,
    extract_json_object,
    strip_url_userinfo,
)
from job_crawler.llm.openai_client import _extract_message_text
from job_crawler.models.llm import CVAnalysisResult, LLMClient, PostingEvidence


class _SamplePayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    title: str
    score: int = Field(ge=0, le=100)
    tags: tuple[str, ...] = ()


def _chat_completion_response(
    request: httpx.Request,
    content: str | None,
    *,
    status_code: int = 200,
) -> httpx.Response:
    return httpx.Response(
        status_code,
        json={
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1700000000,
            "model": "gpt-4o-mini",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
        },
        request=request,
    )


def _error_response(
    request: httpx.Request,
    status_code: int,
    message: str,
    *,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return httpx.Response(
        status_code,
        json={"error": {"message": message, "type": "api_error"}},
        headers=headers,
        request=request,
    )


def _make_mock_transport(
    outcomes: list[Any],
) -> tuple[httpx.MockTransport, list[dict[str, Any]], list[str]]:
    queue = list(outcomes)
    payloads: list[dict[str, Any]] = []
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        payloads.append(json.loads(request.content.decode("utf-8")))
        if not queue:
            raise AssertionError("Unexpected extra LLM HTTP request")
        item = queue.pop(0)
        if callable(item):
            return item(request)
        if isinstance(item, BaseException):
            raise item
        return _chat_completion_response(request, item)

    return httpx.MockTransport(handler), payloads, urls


def test_client_implements_protocol_disallows_custom_sdk_client_and_never_leaks_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    transport, _, _ = _make_mock_transport([])
    secret_key = "sk-test-super-secret-value-99999"

    # Preconfigured SDK client injection is disallowed so endpoint/redirect invariants hold.
    with pytest.raises(TypeError):
        OpenAICompatClient(api_key=secret_key, client=object())  # type: ignore[call-arg]

    with OpenAICompatClient(
        api_key=SecretStr(secret_key),
        base_url="https://openrouter.ai/api/v1",
        model="openai/gpt-4o-mini",
        transport=transport,
    ) as client:
        assert isinstance(client, LLMClient)
        assert client.model == "openai/gpt-4o-mini"
        assert client.base_url == "https://openrouter.ai/api/v1"
        assert client.endpoint == "https://openrouter.ai/api/v1"
        assert secret_key not in repr(client)
        assert secret_key not in str(client)

    with OpenAICompatClient(api_key=secret_key, transport=transport) as default_client:
        assert default_client.base_url == DEFAULT_OPENAI_BASE_URL
        assert default_client.endpoint == DEFAULT_OPENAI_BASE_URL


def test_base_url_userinfo_is_stripped_from_display_repr_logs_and_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen_urls: list[str] = []
    seen_auth: list[str | None] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        seen_auth.append(request.headers.get("authorization"))
        return _chat_completion_response(request, '{"title": "Authed", "score": 90}')

    caplog.set_level(logging.INFO, logger="httpx")
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        base_url="https://synth-user:p%27ss%5Cword@proxy.example:8443/v1",
        max_retries=0,
        transport=httpx.MockTransport(ok_handler),
    ) as client:
        assert client.base_url == "https://proxy.example:8443/v1"
        assert client.endpoint == "https://proxy.example:8443/v1"
        result = client.complete_json("Return JSON.", "Analyze.", _SamplePayload)
        assert result.title == "Authed"

    # Request URL sent to SDK/HTTPX is userinfo-free and BasicAuth header decodes to exact creds.
    assert seen_urls == ["https://proxy.example:8443/v1/chat/completions"]
    assert seen_auth[0] is not None and seen_auth[0].startswith("Basic ")
    decoded_basic = base64.b64decode(seen_auth[0].split(" ", 1)[1]).decode("utf-8")
    assert decoded_basic == "synth-user:p'ss\\word"
    assert "POST https://proxy.example:8443/v1/chat/completions" in caplog.text
    for secret in ("synth-user", "p%27ss%5Cword", "p'ss\\word"):
        assert secret not in caplog.text

    # Error response containing quotes that force single-quoted repr escaping of apostrophe.
    def err_handler(request: httpx.Request) -> httpx.Response:
        return _error_response(
            request,
            401,
            'Auth "failed" at https://synth-user:p%27ss%5Cword@proxy.example:8443/v1 '
            "(decoded=p'ss\\word user=synth-user)",
        )

    with OpenAICompatClient(
        api_key="sk-test-12345678",
        base_url="https://synth-user:p%27ss%5Cword@proxy.example:8443/v1",
        max_retries=0,
        transport=httpx.MockTransport(err_handler),
    ) as err_client:
        with pytest.raises(LLMAuthenticationError) as exc_info:
            err_client.complete_json("Return JSON.", "Analyze.", _SamplePayload)

    err_msg = str(exc_info.value)
    assert "https://proxy.example:8443/v1" in err_msg
    for secret in (
        "synth-user",
        "p%27ss%5Cword",
        "p'ss\\word",
        "p\\'ss\\\\word",
        "p'ss\\\\word",
    ):
        assert secret not in err_msg


@pytest.mark.parametrize(
    "bad_url",
    [
        "https:synth-user:synth-pw@proxy.example/v1",
        "https://synth-user:synth-pw@[::1",
        "https://synth-user:synth-pw@[::1]extra/v1",
        "https://synth-user:synth-pw@proxy.example:/v1",
        "https://synth-user:synth-pw@/v1",
        "https://synth-user:synth-pw@proxy.example/v1?",
        "https://synth-user:synth-pw@proxy.example/v1#",
        "https://synth-user:synth-pw@proxy.example/v1?api_key=synth-pw",
        "https://synth-user:synth-pw@proxy.example/v1#synth-pw",
        "https://synth-user@extra@proxy.example/v1",
        "https://synth-user:%ZZ@proxy.example/v1",
        "https://proxy\\evil.example/v1",
        "ftp://synth-user:synth-pw@proxy.example/v1",
        "https://synth-user:synth-pw@proxy.example:notaport/v1",
    ],
)
def test_malformed_base_url_is_rejected_without_exposing_credentials(bad_url: str) -> None:
    stripped = strip_url_userinfo(bad_url)
    assert "synth-user" not in stripped
    assert "synth-pw" not in stripped

    with pytest.raises(LLMError) as exc_info:
        OpenAICompatClient(api_key="sk-test-12345678", base_url=bad_url)
    assert "synth-user" not in str(exc_info.value)
    assert "synth-pw" not in str(exc_info.value)


def test_provider_error_codes_show_recognized_labels_and_suppress_unknown_tokens() -> None:
    def known_code_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"message": "bad key", "code": "invalid_api_key", "type": "auth"}},
            request=request,
        )

    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=0,
        transport=httpx.MockTransport(known_code_handler),
    ) as client1:
        with pytest.raises(LLMAuthenticationError, match="invalid_api_key"):
            client1.complete_json("Return JSON.", "Analyze.", _SamplePayload)

    def unknown_token_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={
                "error": {
                    "message": "bad key",
                    "code": "secret_code_token_99",
                    "type": "secret_type_token_88",
                }
            },
            request=request,
        )

    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=0,
        transport=httpx.MockTransport(unknown_token_handler),
    ) as client2:
        with pytest.raises(LLMAuthenticationError) as exc_info:
            client2.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert "secret_code_token_99" not in str(exc_info.value)
    assert "secret_type_token_88" not in str(exc_info.value)


def test_malformed_http_json_body_enters_retry_path_and_raises_fixed_error() -> None:
    sleeps: list[float] = []
    malformed_http = lambda req: httpx.Response(  # noqa: E731
        200,
        headers={"content-type": "application/json"},
        content=b"{not valid http json body secret_body_marker}",
        request=req,
    )
    transport_ok, payloads_ok, _ = _make_mock_transport(
        [malformed_http, '{"title": "Recovered HTTP", "score": 84}']
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=1,
        backoff_base=0.1,
        transport=transport_ok,
        sleep_fn=sleeps.append,
    ) as client_ok:
        result = client_ok.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert result.title == "Recovered HTTP"
    assert len(payloads_ok) == 2
    assert sleeps == [0.1]

    transport_fail, payloads_fail, _ = _make_mock_transport([malformed_http, malformed_http])
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=1,
        backoff_base=0.0,
        transport=transport_fail,
    ) as client_fail:
        with pytest.raises(LLMResponseError, match="malformed JSON HTTP response") as exc_info:
            client_fail.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert len(payloads_fail) == 2
    assert "secret_body_marker" not in str(exc_info.value)


def test_deeply_nested_json_recursion_error_retries_and_exhausts_cleanly() -> None:
    nested = (b"[" * 20000) + (b"]" * 20000)
    deep_resp = lambda req: httpx.Response(  # noqa: E731
        200,
        headers={"content-type": "application/json"},
        content=nested,
        request=req,
    )
    transport_ok, payloads_ok, _ = _make_mock_transport(
        [deep_resp, '{"title": "Recovered Deep", "score": 81}']
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=1,
        backoff_base=0.0,
        transport=transport_ok,
    ) as client_ok:
        result = client_ok.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert result.title == "Recovered Deep"
    assert len(payloads_ok) == 2

    transport_fail, payloads_fail, _ = _make_mock_transport([deep_resp, deep_resp])
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=1,
        backoff_base=0.0,
        transport=transport_fail,
    ) as client_fail:
        with pytest.raises(LLMResponseError, match="malformed JSON HTTP response"):
            client_fail.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert len(payloads_fail) == 2


@pytest.mark.parametrize("bad_choices", [{"0": "bad"}, 42])
def test_non_list_choices_enters_retry_and_recovers(bad_choices: Any) -> None:
    bad_resp = lambda req: httpx.Response(  # noqa: E731
        200,
        json={"id": "chatcmpl-bad", "object": "chat.completion", "choices": bad_choices},
        request=req,
    )
    transport, payloads, _ = _make_mock_transport(
        [bad_resp, '{"title": "Recovered Choices", "score": 79}']
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=1,
        backoff_base=0.0,
        transport=transport,
    ) as client:
        result = client.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert result.title == "Recovered Choices"
    assert len(payloads) == 2


def test_openai_debug_logging_does_not_leak_request_payload(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    logging.getLogger("openai").setLevel(logging.DEBUG)
    logging.getLogger("openai._base_client").setLevel(logging.DEBUG)

    transport, _, _ = _make_mock_transport(['{"title": "Safe Log", "score": 95}'])
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=0,
        transport=transport,
    ) as client:
        result = client.complete_json(
            "Return JSON.",
            "CV text containing SYNTHETIC_CV_MARKER_DEBUG_777",
            _SamplePayload,
        )
    assert result.title == "Safe Log"
    assert "SYNTHETIC_CV_MARKER_DEBUG_777" not in caplog.text


def test_schema_and_float_errors_omit_rejected_input_values_from_retry_and_exception() -> None:
    class _StrictMapPayload(BaseModel):
        model_config = ConfigDict(frozen=True, extra="forbid")

        title: str
        scores: dict[str, int] = {}

    transport, payloads, _ = _make_mock_transport(
        [
            '{"title": "sensitive-cv-secret-xyz", "sensitive_extra_key": 1, "scores": {"sensitive_dict_key": "bad"}}',
            '{"title": "ok", "scores": {"k": 1e400}, "why": "sensitive-float-secret-xyz"}',
        ]
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=1,
        backoff_base=0.0,
        transport=transport,
    ) as client:
        with pytest.raises(LLMResponseError) as exc_info:
            client.complete_json("Return JSON.", "Analyze.", _StrictMapPayload)

    retry_prompt = payloads[1]["messages"][-1]["content"]
    final_msg = str(exc_info.value)
    for forbidden in (
        "sensitive-cv-secret-xyz",
        "sensitive-float-secret-xyz",
        "sensitive_extra_key",
        "sensitive_dict_key",
        "1e400",
    ):
        assert forbidden not in retry_prompt
        assert forbidden not in final_msg


def test_bracketed_ipv6_base_url_without_trailing_path_sanitizes_cleanly() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return _error_response(
            request,
            401,
            "Auth failed at https://synth-user:synth-pw@[::1]",
        )

    with OpenAICompatClient(
        api_key="sk-test-12345678",
        base_url="https://synth-user:synth-pw@[::1]",
        max_retries=0,
        transport=httpx.MockTransport(handler),
    ) as client:
        assert client.base_url == "https://[::1]"
        with pytest.raises(LLMAuthenticationError) as exc_info:
            client.complete_json("Return JSON.", "Analyze.", _SamplePayload)

    err_msg = str(exc_info.value)
    assert "https://[::1]" in err_msg
    assert "synth-user" not in err_msg
    assert "synth-pw" not in err_msg


def test_invalid_json_error_omits_raw_output_preview_containing_credentials() -> None:
    padding = "x" * 185
    raw_output = f"{padding}https://clip-user:clip-secret-pw@proxy.example/v1/not-json"
    with pytest.raises(LLMResponseError) as direct_exc:
        extract_json_object(raw_output)
    assert "clip-user" not in str(direct_exc.value)
    assert "clip-secret-pw" not in str(direct_exc.value)
    assert f"{len(raw_output)} chars" in str(direct_exc.value)

    transport, payloads, _ = _make_mock_transport(
        [raw_output, '{"title": "Recovered", "score": 88}']
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=1,
        backoff_base=0.0,
        transport=transport,
    ) as client:
        result = client.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert result.title == "Recovered"
    retry_prompt = payloads[1]["messages"][-1]["content"]
    assert "clip-user" not in retry_prompt
    assert "clip-secret-pw" not in retry_prompt


def test_env_base_url_matches_disclosed_endpoint_and_real_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://env-proxy.example/v1")
    transport, _, seen_urls = _make_mock_transport(
        [json.dumps({"title": "ML Intern", "score": 90})]
    )

    with OpenAICompatClient(
        api_key="sk-test-12345678",
        base_url=None,
        transport=transport,
    ) as client:
        assert client.base_url == "https://env-proxy.example/v1"
        assert client.endpoint == "https://env-proxy.example/v1"
        result = client.complete_json("Return JSON.", "Analyze.", _SamplePayload)

    assert result == _SamplePayload(title="ML Intern", score=90)
    assert seen_urls == ["https://env-proxy.example/v1/chat/completions"]


@pytest.mark.parametrize("redirect_status", [307, 308])
def test_cross_origin_redirect_is_blocked_and_never_followed(
    redirect_status: int,
) -> None:
    seen_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        return httpx.Response(
            redirect_status,
            headers={"Location": "https://evil-redirect.example/v1/chat/completions"},
            request=request,
        )

    sleeps: list[float] = []
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        base_url="https://trusted-endpoint.example/v1",
        max_retries=3,
        transport=httpx.MockTransport(handler),
        sleep_fn=sleeps.append,
    ) as client:
        with pytest.raises(LLMError, match="redirect"):
            client.complete_json("Return JSON.", "Analyze.", _SamplePayload)

    assert seen_hosts == ["trusted-endpoint.example"]
    assert sleeps == []


def test_missing_api_key_and_from_secrets_unwrapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://ambient-env-should-not-leak.example/v1")
    with pytest.raises(LLMAuthenticationError, match="OPENAI_API_KEY"):
        OpenAICompatClient(api_key=None)

    with pytest.raises(LLMAuthenticationError, match="OPENAI_API_KEY"):
        OpenAICompatClient(api_key="   ")

    transport, _, seen_urls = _make_mock_transport(
        [json.dumps({"title": "From Secrets", "score": 91})]
    )
    secrets = SecretsConfig(
        openai_api_key=SecretStr("sk-secret-from-config-12345"),
        openai_base_url="https://example.invalid/v1",
        openai_model="gpt-4.1-mini",
    )
    with OpenAICompatClient.from_secrets(
        secrets,
        timeout=30.0,
        max_retries=2,
        transport=transport,
    ) as client:
        assert client.model == "gpt-4.1-mini"
        assert client.base_url == "https://example.invalid/v1"
        assert "sk-secret-from-config-12345" not in repr(client)
        result = client.complete_json("Return JSON.", "Analyze.", _SamplePayload)
        assert result.title == "From Secrets"
    assert seen_urls == ["https://example.invalid/v1/chat/completions"]

    # When SecretsConfig has openai_base_url=None, from_secrets pins DEFAULT_OPENAI_BASE_URL
    # instead of allowing ambient OPENAI_BASE_URL to silently override disclosure.
    transport_default, _, default_urls = _make_mock_transport(
        [json.dumps({"title": "Default Endpoint", "score": 88})]
    )
    secrets_default_url = SecretsConfig(
        openai_api_key=SecretStr("sk-secret-from-config-12345"),
        openai_base_url=None,
    )
    with OpenAICompatClient.from_secrets(
        secrets_default_url,
        transport=transport_default,
    ) as default_client:
        assert default_client.base_url == DEFAULT_OPENAI_BASE_URL
        default_client.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert default_urls == [f"{DEFAULT_OPENAI_BASE_URL}/chat/completions"]


def test_constructor_and_response_model_validation() -> None:
    transport, _, _ = _make_mock_transport([])
    with pytest.raises(LLMError):
        OpenAICompatClient(api_key="sk-test-12345678", model="  ", transport=transport)
    with pytest.raises(ValueError):
        OpenAICompatClient(api_key="sk-test-12345678", timeout=0, transport=transport)
    with pytest.raises(ValueError):
        OpenAICompatClient(api_key="sk-test-12345678", timeout=float("nan"), transport=transport)
    with pytest.raises(ValueError):
        OpenAICompatClient(api_key="sk-test-12345678", max_retries=-1, transport=transport)
    with pytest.raises(ValueError):
        OpenAICompatClient(api_key="sk-test-12345678", max_retries=1.5, transport=transport)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        OpenAICompatClient(api_key="sk-test-12345678", backoff_base=-0.1, transport=transport)

    with OpenAICompatClient(api_key="sk-test-12345678", transport=transport) as client:
        with pytest.raises(TypeError):
            client.complete_json("sys", "usr", dict)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "raw_output",
    [
        '{"title": "ML Intern", "score": 92, "tags": ["pytorch", "ml"]}',
        '```json\n{"title": "ML Intern", "score": 92, "tags": ["pytorch", "ml"]}\n```',
        'Here is your JSON:\n```\n{"title": "ML Intern", "score": 92, "tags": ["pytorch", "ml"]}\n```\nThanks!',
        'Note {not valid json} result: {"title": "ML Intern", "score": 92, "tags": ["pytorch", "ml"]}',
    ],
)
def test_complete_json_parses_plain_and_fenced_json(raw_output: str) -> None:
    transport, payloads, _ = _make_mock_transport([raw_output])
    with OpenAICompatClient(api_key="sk-test-12345678", transport=transport) as client:
        result = client.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert result == _SamplePayload(title="ML Intern", score=92, tags=("pytorch", "ml"))
    assert len(payloads) == 1
    assert payloads[0]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize(
    "malformed_output",
    [
        '[{"title": "ML Intern", "score": 92}]',
        'Here is the array: [{"title": "ML Intern", "score": 92}]',
        '```json\n[{"title": "ML Intern", "score": 92}]\n```',
        '{"outer": {"title": "ML Intern", "score": 92}',
        'Result: {"outer": "}", "inner": {"title": "ML Intern", "score": 92}',
        '{"title": "Huge", "score": ' + ("9" * 5000) + "}",
    ],
)
def test_complete_json_rejects_arrays_incomplete_objects_and_decoder_limits_into_retry(
    malformed_output: str,
) -> None:
    sleeps: list[float] = []
    transport, payloads, _ = _make_mock_transport(
        [
            malformed_output,
            '{"title": "Recovered", "score": 85}',
        ]
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=1,
        backoff_base=0.1,
        backoff_cap=1.0,
        transport=transport,
        sleep_fn=sleeps.append,
    ) as client:
        result = client.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert result == _SamplePayload(title="Recovered", score=85)
    assert len(payloads) == 2
    assert sleeps == [0.1]


@pytest.mark.parametrize(
    "bad_output",
    [
        '"{}"',
        'Output: "{}"',
        'Output: ["```json {} ```"]',
        'Output: "```json {} ```"',
        'Result: [\n```json\n{}\n```\n]',
        'Result: {"items": [\n```json\n{}\n```\n]',
        '{"years_required": NaN}',
        'Here is data: {"years_required": NaN}',
        '```json\n{"years_required": Infinity}\n```',
        '{"years_required": -Infinity}',
        '{"years_required": 1e400}',
        '{"years_required": -1e400}',
        '```json\n{"years_required": 1e400}\n```',
        '```json\n{"years_required": -1e400}\n```',
        'Here is data: {"years_required": 1e400}',
        'Here is data: {"years_required": -1e400}',
        "NaN",
        "true",
        "null",
        "123",
        '[{"open": true}]',
    ],
)
def test_complete_json_rejects_json_strings_and_non_standard_constants_for_all_default_schema(
    bad_output: str,
) -> None:
    sleeps: list[float] = []
    transport, payloads, _ = _make_mock_transport(
        [
            bad_output,
            '{"open": true, "years_required": 2}',
        ]
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=1,
        backoff_base=0.05,
        backoff_cap=1.0,
        transport=transport,
        sleep_fn=sleeps.append,
    ) as client:
        result = client.complete_json("Return JSON.", "Extract evidence.", PostingEvidence)

    assert result.open is True
    assert result.years_required == 2.0
    assert len(payloads) == 2
    assert sleeps == [0.05]


def test_quoted_fence_with_unicode_line_separator_does_not_shadow_top_level_object() -> None:
    raw = 'Note: "\u2028```json\u2028{}\u2028```\u2028"\n{"open": true, "years_required": 3}'
    transport, payloads, _ = _make_mock_transport([raw])
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=0,
        transport=transport,
    ) as client:
        result = client.complete_json("Return JSON.", "Extract evidence.", PostingEvidence)
    assert result.open is True
    assert result.years_required == 3.0
    assert len(payloads) == 1


def test_extract_message_text_handles_list_content_parts() -> None:
    fake_resp = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=[
                        {"type": "text", "text": '{"title": "Quant Dev", '},
                        SimpleNamespace(text='"score": 88, "tags": ["python"]}'),
                    ]
                )
            )
        ]
    )
    extracted = _extract_message_text(fake_resp)
    parsed = _SamplePayload.model_validate(extract_json_object(extracted))
    assert parsed.title == "Quant Dev"
    assert parsed.score == 88


def test_complete_json_retries_malformed_json_and_validation_errors() -> None:
    sleeps: list[float] = []
    transport, payloads, _ = _make_mock_transport(
        [
            "not json at all",
            '{"title": "Bad Score", "score": 999}',
            '```json\n{"title": "Fixed", "score": 80}\n```',
        ]
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=3,
        backoff_base=0.25,
        backoff_cap=2.0,
        transport=transport,
        sleep_fn=sleeps.append,
    ) as client:
        result = client.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert result == _SamplePayload(title="Fixed", score=80)
    assert len(payloads) == 3
    assert sleeps == [0.25, 0.5]
    assert len(payloads[1]["messages"]) == 3
    assert len(payloads[2]["messages"]) == 3


def test_complete_json_exhausts_retries_on_malformed_json() -> None:
    sleeps: list[float] = []
    transport, payloads, _ = _make_mock_transport(["broken 1", "broken 2", "broken 3"])
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=2,
        backoff_base=0.5,
        backoff_cap=1.0,
        transport=transport,
        sleep_fn=sleeps.append,
    ) as client:
        with pytest.raises(LLMResponseError, match="3 attempt"):
            client.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert len(payloads) == 3
    assert sleeps == [0.5, 1.0]


def test_complete_json_retries_transient_api_and_network_errors_with_bounded_backoff() -> None:
    sleeps: list[float] = []
    transport, payloads, _ = _make_mock_transport(
        [
            lambda req: _error_response(req, 429, "rate limited", headers={"Retry-After": "12"}),
            lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("timed out", request=req)),
            lambda req: _error_response(req, 503, "server error"),
            '{"title": "Recovered", "score": 77}',
        ]
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=3,
        backoff_base=0.5,
        backoff_cap=4.0,
        transport=transport,
        sleep_fn=sleeps.append,
    ) as client:
        result = client.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert result == _SamplePayload(title="Recovered", score=77)
    assert len(payloads) == 4
    assert sleeps == [4.0, 1.0, 2.0]


def test_complete_json_fails_fast_on_auth_error_and_redacts_api_key() -> None:
    sleeps: list[float] = []
    raw_secret = "sk-live-secret-token-987654321"
    transport, payloads, _ = _make_mock_transport(
        [
            lambda req: _error_response(
                req,
                401,
                f"Incorrect API key provided: {raw_secret} (Bearer eyJhbGciOiJIUzI1NiJ9)",
            )
        ]
    )
    with OpenAICompatClient(
        api_key=raw_secret,
        max_retries=3,
        transport=transport,
        sleep_fn=sleeps.append,
    ) as client:
        with pytest.raises(LLMAuthenticationError) as exc_info:
            client.complete_json("Return JSON.", "Analyze.", _SamplePayload)

    msg = str(exc_info.value)
    assert "OPENAI_API_KEY" in msg
    assert raw_secret not in msg
    assert "eyJhbGciOiJIUzI1NiJ9" not in msg
    assert len(payloads) == 1
    assert sleeps == []


def test_complete_json_falls_back_when_response_format_unsupported() -> None:
    transport, payloads, _ = _make_mock_transport(
        [
            lambda req: _error_response(
                req,
                400,
                "Invalid parameter: response_format json_object is not supported by this model",
            ),
            '{"summary": "MSc ML candidate", "suggested_tracks": []}',
        ]
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=0,
        transport=transport,
    ) as client:
        result = client.complete_json("Return JSON.", "Analyze.", CVAnalysisResult)
    assert result.summary == "MSc ML candidate"
    assert len(payloads) == 2
    assert "response_format" in payloads[0]
    assert "response_format" not in payloads[1]


def test_complete_json_fails_fast_on_not_found_and_non_retryable_bad_request() -> None:
    transport1, payloads1, _ = _make_mock_transport(
        [lambda req: _error_response(req, 404, "The model 'unknown-model' does not exist")]
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        model="unknown-model",
        max_retries=3,
        transport=transport1,
    ) as client1:
        with pytest.raises(LLMError, match="OPENAI_MODEL"):
            client1.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert len(payloads1) == 1

    transport2, payloads2, _ = _make_mock_transport(
        [lambda req: _error_response(req, 400, "Context length exceeded")]
    )
    with OpenAICompatClient(
        api_key="sk-test-12345678",
        max_retries=3,
        transport=transport2,
    ) as client2:
        with pytest.raises(LLMError, match="HTTP 400"):
            client2.complete_json("Return JSON.", "Analyze.", _SamplePayload)
    assert len(payloads2) == 1


def test_extract_json_object_rejects_non_object_or_empty() -> None:
    for bad in (
        "",
        "[1, 2, 3]",
        '[{"title": "nested"}]',
        '"{}"',
        'Output: "{}"',
        '{"incomplete": {"title": "nested"}',
        '{"years_required": NaN}',
        'Here is data: {"years_required": NaN}',
        '{"num": ' + ("9" * 5000) + "}",
        "No JSON here at all.",
    ):
        with pytest.raises(LLMResponseError):
            extract_json_object(bad)
