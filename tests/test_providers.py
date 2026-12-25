"""Provider choice, keys, caching and pricing, with fake transports."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from flowsmith.models import CompletionRequest
from flowsmith.policy import find_repo_root
from flowsmith.providers import (
    AnthropicProvider,
    MockProvider,
    OpenAIProvider,
    ProviderError,
    build_provider,
)


def _request() -> CompletionRequest:
    return CompletionRequest(
        role="reviewer",
        system="system",
        user="user",
        scenario="staging_ingest",
        iteration=1,
        hints={"tests_passed": True},
    )


def test_default_provider_is_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FLOWSMITH_PROVIDER", raising=False)
    monkeypatch.delenv("FLOWSITH_PROVIDER", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "present-but-unused")
    provider = build_provider(None, find_repo_root())
    assert provider.name == "mock"


@pytest.mark.parametrize("variable", ["FLOWSMITH_PROVIDER", "FLOWSITH_PROVIDER"])
def test_provider_from_environment(monkeypatch: pytest.MonkeyPatch, variable: str) -> None:
    monkeypatch.delenv("FLOWSMITH_PROVIDER", raising=False)
    monkeypatch.delenv("FLOWSITH_PROVIDER", raising=False)
    monkeypatch.setenv(variable, "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "present-but-unused")
    assert build_provider(None, find_repo_root()).name == "openai"


def test_openai_requires_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="OPENAI_API_KEY"):
        OpenAIProvider()


def test_openai_transport_is_injected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    seen: dict[str, object] = {}

    def transport(url: str, headers: dict[str, str], payload: dict[str, object]) -> dict[str, object]:
        seen["url"] = url
        seen["auth"] = headers["Authorization"]
        seen["payload"] = payload
        body = {"approved": True, "rubric": [], "requested_changes": [], "notes": []}
        return {
            "choices": [{"message": {"content": json.dumps(body)}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2},
        }

    response = OpenAIProvider(transport=transport).complete(_request())
    assert seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["auth"] == "Bearer test-key"
    assert response.output_tokens == 2
    assert response.cost_usd > 0


class _FakeStream:
    def __init__(self, message: object) -> None:
        self._message = message

    def __enter__(self) -> _FakeStream:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def get_final_message(self) -> object:
        return self._message


def _fake_anthropic(message: object, seen: dict[str, object]) -> object:
    def stream(**params: object) -> _FakeStream:
        seen.update(params)
        return _FakeStream(message)

    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))


def _claude_message(text: str, *, stop: str = "end_turn", **usage: int) -> object:
    counts = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    counts.update(usage)
    return SimpleNamespace(
        model="claude-opus-5-5",
        stop_reason=stop,
        stop_details=None,
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(**counts),
    )


def test_anthropic_caches_the_system_prefix_and_counts_cached_tokens() -> None:
    seen: dict[str, object] = {}
    message = _claude_message(
        '{"summary": "s", "files": []}',
        input_tokens=100,
        output_tokens=50,
        cache_read_input_tokens=9_000,
        cache_creation_input_tokens=0,
    )
    provider = AnthropicProvider(client=_fake_anthropic(message, seen), max_output_tokens=4096)
    response = provider.complete(_request())
    system = seen["system"]
    assert isinstance(system, list)
    assert system[0]["text"] == "system"
    assert system[0]["cache_control"] == {"type": "ephemeral"}
    assert seen["messages"] == [{"role": "user", "content": "user"}]
    assert seen["model"] == "claude-opus-5-5"
    assert seen["fallbacks"] == "default"
    assert seen["max_tokens"] >= 32_000
    assert response.content == '{"summary": "s", "files": []}'
    assert response.input_tokens == 9_100
    assert response.cached_input_tokens == 9_000
    assert response.cache_write_tokens == 0
    # 100 uncached at $4/M, 9000 cache reads at $0.20/M, 50 output at $20/M (pricing.toml).
    assert response.cost_usd == pytest.approx((100 * 4.0 + 9_000 * 0.20 + 50 * 20.0) / 1_000_000)


def test_anthropic_reports_truncation_and_refusal() -> None:
    seen: dict[str, object] = {}
    cut = _claude_message('{"files": [', stop="max_tokens", input_tokens=5, output_tokens=5)
    assert AnthropicProvider(client=_fake_anthropic(cut, seen)).complete(_request()).finish_reason == "length"
    refused = _claude_message("", stop="refusal", input_tokens=5)
    with pytest.raises(ProviderError, match="declined"):
        AnthropicProvider(client=_fake_anthropic(refused, seen)).complete(_request())


def test_anthropic_needs_a_key_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider()


def test_unknown_model_uses_the_default_price() -> None:
    from flowsmith.pricing import estimate_cost, load_prices

    table = load_prices()
    assert estimate_cost("not-a-model", 1_000_000, 0) == table.default.input


def test_mock_replays_the_buggy_watermark_once() -> None:
    provider = MockProvider(find_repo_root())
    first = provider.complete(
        CompletionRequest(
            role="coder",
            system="s",
            user="u",
            scenario="facts_and_late_arrivals",
            iteration=1,
        )
    )
    second = provider.complete(
        CompletionRequest(
            role="coder",
            system="s",
            user="u",
            scenario="facts_and_late_arrivals",
            iteration=2,
        )
    )
    buggy = json.loads(first.content)
    fixed = json.loads(second.content)
    buggy_text = next(item["content"] for item in buggy["files"] if item["path"].endswith("incremental.py"))
    fixed_text = next(item["content"] for item in fixed["files"] if item["path"].endswith("incremental.py"))
    assert 'WATERMARK_OP = ">="' in buggy_text
    assert 'WATERMARK_OP = ">"' in fixed_text


def _cli_reply(**fields: object) -> str:
    base: dict[str, object] = {
        "type": "result",
        "is_error": False,
        "stop_reason": "end_turn",
        "result": '{"summary": "s", "files": []}',
        "usage": {
            "input_tokens": 10,
            "cache_read_input_tokens": 200,
            "cache_creation_input_tokens": 50,
            "output_tokens": 40,
        },
    }
    base.update(fields)
    return json.dumps(base)


def test_claude_code_runs_the_cli_headless_and_counts_cache_tokens() -> None:
    from flowsmith.providers import ClaudeCodeProvider

    seen: dict[str, object] = {}

    def runner(args: list[str], stdin: str, timeout_s: float) -> str:
        seen["args"] = args
        seen["stdin"] = stdin
        seen["timeout"] = timeout_s
        seen["system"] = Path(args[args.index("--system-prompt-file") + 1]).read_text(encoding="utf-8")
        return _cli_reply()

    provider = ClaudeCodeProvider(runner=runner, binary="claude", request_timeout_s=30)
    response = provider.complete(
        CompletionRequest(role="dev", system="SYSTEM", user="USER", scenario="staging_ingest", iteration=1)
    )
    args = seen["args"]
    assert isinstance(args, list)
    assert args[:4] == ["claude", "-p", "--output-format", "json"]
    assert args[args.index("--model") + 1] == "claude-opus-5-5"
    assert args[args.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in args and "--no-session-persistence" in args
    assert seen["system"] == "SYSTEM"
    assert seen["stdin"] == "USER"
    assert seen["timeout"] == 30
    assert not Path(args[args.index("--system-prompt-file") + 1]).exists()
    assert response.content == '{"summary": "s", "files": []}'
    assert response.input_tokens == 260
    assert response.cached_input_tokens == 200
    assert response.cache_write_tokens == 50
    assert response.output_tokens == 40
    assert response.cost_usd > 0


def test_claude_code_maps_max_tokens_and_raises_on_errors() -> None:
    from flowsmith.providers import ClaudeCodeProvider

    request = CompletionRequest(role="dev", system="s", user="u", scenario="staging_ingest", iteration=1)
    cut = ClaudeCodeProvider(runner=lambda *_a: _cli_reply(stop_reason="max_tokens"), binary="claude")
    assert cut.complete(request).finish_reason == "length"
    failed = ClaudeCodeProvider(
        runner=lambda *_a: _cli_reply(is_error=True, api_error_status=429, result="rate limited"), binary="claude"
    )
    with pytest.raises(ProviderError, match="429"):
        failed.complete(request)
    garbage = ClaudeCodeProvider(runner=lambda *_a: "not json", binary="claude")
    with pytest.raises(ProviderError, match="non-JSON"):
        garbage.complete(request)
