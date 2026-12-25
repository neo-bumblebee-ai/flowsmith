"""LLM providers. Mock is the default so CI and demos need no API key."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from flowsmith.catalog import SCENARIOS, read_scenario_files
from flowsmith.models import (
    ChangeSet,
    CompletionRequest,
    CompletionResponse,
    DeployDoc,
    DesignDoc,
    LaunchDoc,
    Plan,
    RequirementsDoc,
    Review,
    RubricItem,
    TessVerdict,
)
from flowsmith.pricing import estimate_cost
from flowsmith.roles import contract_yaml

__all__ = ["estimate_cost"]

# Dev's completion cap. A full warehouse module runs 3-5k tokens and a spec can own
# three of them, so 4096 cut replies off mid-file. Output is billed only as it is
# generated, so a higher ceiling costs nothing unless Dev needs it.
LIVE_MAX_OUTPUT_TOKENS = 16_384


class ProviderError(RuntimeError):
    pass


@runtime_checkable
class LLMProvider(Protocol):
    name: str
    model: str

    def complete(self, request: CompletionRequest) -> CompletionResponse: ...


def _tokens(text: str) -> int:
    return max(1, len(text) // 4)


class MockProvider:
    """Replay the bundled Northwind files. The loop, tools, and tests are real."""

    name = "mock"
    model = "mock"

    def __init__(self, project_root: Path) -> None:
        self.root = project_root / "examples" / "northwind"
        self.project = project_root

    def _spec_body(self, scenario_id: str) -> str:
        for path in sorted((self.project / "specs").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            if not text.startswith("---"):
                continue
            front = text.split("---", 2)[1]
            if f"\nid: {scenario_id}\n" in f"\n{front}":
                return text.split("---", 2)[2]
        raise ProviderError(f"mock provider cannot find spec {scenario_id}")

    def complete(self, request: CompletionRequest) -> CompletionResponse:
        scenario = SCENARIOS.get(request.scenario)
        if scenario is None:
            raise ProviderError(
                f"mock provider has no scenario {request.scenario!r}. "
                "Live providers are selected with --provider openai or --provider anthropic."
            )
        if request.role == "planner":
            payload: dict[str, Any] = Plan(
                summary=scenario.summary,
                tasks=list(scenario.files),
                acceptance=list(scenario.acceptance),
            ).model_dump()
        elif request.role in {"coder", "dev"}:
            files = [
                {"path": path, "content": text}
                for path, text in read_scenario_files(self.root, scenario, request.iteration)
            ]
            payload = ChangeSet(summary=scenario.summary, files=files).model_dump()
        elif request.role == "tester":
            files = [
                {"path": path, "content": (self.root / path).read_text(encoding="utf-8")} for path in scenario.tests
            ]
            payload = ChangeSet(summary=f"Tests for {scenario.id}", files=files).model_dump()
        elif request.role == "reviewer":
            passed = bool(request.hints.get("tests_passed"))
            payload = review_from_tests(passed).model_dump()
        elif request.role == "riya":
            payload = RequirementsDoc(
                summary=scenario.summary,
                business_rules=list(scenario.acceptance),
                entities=["policyholder", "buyer", "policy", "premium", "claim"],
                grain=scenario.summary,
                scd=["policyholder", "buyer", "policy", "credit limit"],
                dq=["grain", "referential integrity", "no overlapping SCD2 ranges"],
                slas=["a failed step can resume without duplicating facts"],
                acceptance=list(scenario.acceptance),
                assumptions=["The extracts are synthetic Northwind Assurance files."],
                open_questions=[],
                out_of_scope=["Tables and modules this spec does not name."],
            ).model_dump()
        elif request.role == "ava":
            body = self._spec_body(scenario.id)
            yaml_text = contract_yaml(scenario.id, body)
            payload = DesignDoc(
                summary=scenario.summary,
                design_md=(
                    f"# Design: {scenario.title}\n\n{scenario.summary}\n\n"
                    "Public names and tables are in `contract.yaml`. "
                    "Dev implements that contract. Tess checks the names before pytest.\n"
                ),
                contract_yaml=yaml_text,
            ).model_dump()
        elif request.role == "tess":
            route = str(request.hints.get("route") or "none")
            if route not in {"dev", "ava", "none"}:
                route = "dev"
            approved = route == "none" and bool(request.hints.get("tests_passed"))
            payload = TessVerdict(
                approved=approved,
                route=route,  # type: ignore[arg-type]
                notes=["Hidden reference tests are the oracle."],
                requested_changes=[] if approved else ["Match the contract and make pytest pass."],
            ).model_dump()
        elif request.role == "dex":
            payload = DeployDoc(
                branch="flowsmith/northwind",
                commit_message=scenario.summary,
                version="0.1.0",
                ddl=(
                    f"-- version: 0.1.0\n-- spec: {scenario.id}\n"
                    "-- branch: flowsmith/northwind\n"
                    "-- Local migration notes. This file does not open a pull request.\n"
                ),
                pr_summary=scenario.summary,
            ).model_dump()
        elif request.role == "leo":
            ready = bool(request.hints.get("ready"))
            payload = LaunchDoc(
                decision="go" if ready else "no-go",
                summary="Local prod dry-run against the synthetic extracts.",
                checklist=[
                    "tess approved" if ready else "tess or the prod probe did not pass",
                    "prod duckdb opened",
                    "source extract re-read matched",
                ],
                row_count=int(request.hints.get("row_count") or 0),
                dq_ok=ready,
                idempotent=bool(request.hints.get("idempotent")),
            ).model_dump()
        else:
            raise ProviderError(f"unknown role {request.role}")
        content = json.dumps(payload)
        prompt = request.system + request.user
        return CompletionResponse(
            content=content,
            input_tokens=_tokens(prompt),
            output_tokens=_tokens(content),
            model=self.model,
            cost_usd=0.0,
        )


def review_from_tests(tests_passed: bool) -> Review:
    if not tests_passed:
        return Review(
            approved=False,
            rubric=[
                RubricItem(criterion="tests_pass", score=0, max_score=2, note="pytest failed"),
                RubricItem(
                    criterion="spec_coverage",
                    score=1,
                    max_score=2,
                    note="implementation does not satisfy the spec yet",
                ),
                RubricItem(criterion="safety", score=1, max_score=1, note="no secrets in the diff"),
            ],
            requested_changes=["Fix the failing tests and keep the public function names from the spec."],
            notes=["Sending the work back to the coder."],
        )
    return Review(
        approved=True,
        rubric=[
            RubricItem(criterion="tests_pass", score=2, max_score=2, note="pytest passed"),
            RubricItem(criterion="spec_coverage", score=2, max_score=2, note="acceptance checks passed"),
            RubricItem(criterion="safety", score=1, max_score=1, note="no secrets in the diff"),
        ],
        requested_changes=[],
        notes=["Approved against the spec rubric."],
    )


Transport = Any


def parse_openai_usage(usage: dict[str, Any] | None) -> tuple[int, int, int]:
    """Return prompt tokens, completion tokens, and cached prompt tokens.

    Cached tokens are recorded only when the API reports them. The cost estimate
    does not apply a cache discount.
    """
    usage = usage or {}
    prompt = int(usage.get("prompt_tokens") or usage.get("prompt_eval_count") or 0)
    completion = int(usage.get("completion_tokens") or usage.get("eval_count") or 0)
    details = usage.get("prompt_tokens_details") or {}
    if not isinstance(details, dict):
        details = {}
    cached = int(
        details.get("cached_tokens") or usage.get("cached_tokens") or usage.get("cache_read_input_tokens") or 0
    )
    return prompt, completion, cached


def _http_post(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float = 120,
) -> dict[str, Any]:
    """POST JSON. ``timeout`` is the per-read socket timeout.

    A streaming body resets that timer on every chunk, so a long Ollama
    generation is not cut off while tokens are still arriving.
    """
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if payload.get("stream"):
            return _read_chat_stream(response)
        return json.loads(response.read().decode("utf-8"))


def _read_chat_stream(response: Any) -> dict[str, Any]:
    """Read an OpenAI SSE stream or an Ollama ``/api/chat`` NDJSON stream.

    Bytes are buffered into lines first. A reasoning model can split one
    ``data:`` event across socket reads; parsing each read as a whole event
    drops the JSON and leaves an empty completion.
    """
    parts: list[str] = []
    reasoning: list[str] = []
    usage: dict[str, Any] = {}
    finish = ""
    buffer = ""

    def consume(line: str) -> bool:
        nonlocal usage, finish
        line = line.strip()
        if not line:
            return False
        if line.startswith("data:"):
            data = line[5:].strip()
            if data == "[DONE]":
                return True
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                return False
            _take_stream_chunk(chunk, parts, reasoning)
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
            choices = chunk.get("choices") or []
            if choices and isinstance(choices[0], dict) and choices[0].get("finish_reason"):
                finish = str(choices[0]["finish_reason"])
            return False
        try:
            chunk = json.loads(line)
        except json.JSONDecodeError:
            return False
        message = chunk.get("message") or {}
        if isinstance(message, dict) and message.get("content"):
            parts.append(str(message["content"]))
        if chunk.get("done"):
            usage = {
                "prompt_tokens": int(chunk.get("prompt_eval_count") or 0),
                "completion_tokens": int(chunk.get("eval_count") or 0),
            }
            return True
        return False

    for raw in response:
        buffer += raw.decode("utf-8", errors="replace")
        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            if consume(line):
                buffer = ""
                break
    if buffer.strip():
        consume(buffer)
    content = "".join(parts).strip()
    thought = "".join(reasoning).strip()
    # A reasoning model can put the change set in reasoning_content and leave a
    # short {"files": []} (or nothing) in content. Keep the reasoning text when
    # the visible content has no file bodies, so the parser can recover them.
    if thought and ("{" in thought or "```" in thought) and not _content_has_files(content):
        content = thought if not content else content + "\n" + thought
    return {
        "choices": [{"message": {"content": content}, "finish_reason": finish}],
        "usage": usage,
        "finish_reason": finish,
    }


def _take_stream_chunk(chunk: dict[str, Any], parts: list[str], reasoning: list[str]) -> None:
    choices = chunk.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return
    choice = choices[0]
    delta = choice.get("delta") or {}
    if isinstance(delta, dict):
        _append_piece(delta.get("content"), parts)
        thought = delta.get("reasoning_content")
        if thought is None:
            thought = delta.get("reasoning")
        _append_piece(thought, reasoning)
    message = choice.get("message") or {}
    if isinstance(message, dict):
        _append_piece(message.get("content"), parts)


def _content_has_files(text: str) -> bool:
    if "```" in text:
        return True
    return '"path"' in text and ('"content"' in text or '"code"' in text or '"body"' in text)


def _append_piece(value: Any, dest: list[str]) -> None:
    if isinstance(value, str) and value:
        dest.append(value)
        return
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item:
                dest.append(item)
            elif isinstance(item, dict) and item.get("text"):
                dest.append(str(item["text"]))


def _message_content(body: dict[str, Any]) -> str:
    choices = body.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") or {}
        if isinstance(message, dict) and message.get("content"):
            return str(message["content"])
    message = body.get("message") or {}
    if isinstance(message, dict) and message.get("content"):
        return str(message["content"])
    return ""


def _usage(body: dict[str, Any]) -> dict[str, Any]:
    usage = body.get("usage")
    if isinstance(usage, dict) and usage:
        return usage
    if "prompt_eval_count" in body or "eval_count" in body:
        return {
            "prompt_tokens": int(body.get("prompt_eval_count") or 0),
            "completion_tokens": int(body.get("eval_count") or 0),
        }
    return {}


class OpenAIProvider:
    name = "openai"

    def __init__(self, transport: Transport | None = None) -> None:
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ProviderError("OPENAI_API_KEY is not set. Use --provider mock to run offline.")
        self._key = key
        self.model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
        self._transport = transport or _http_post

    def complete(self, request: CompletionRequest) -> CompletionResponse:
        payload = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
        }
        body = self._transport(
            "https://api.openai.com/v1/chat/completions",
            {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"},
            payload,
        )
        content = body["choices"][0]["message"]["content"]
        input_tokens, output_tokens, cached = parse_openai_usage(body.get("usage"))
        if input_tokens == 0 and output_tokens == 0:
            input_tokens = _tokens(request.user)
            output_tokens = _tokens(content)
        return CompletionResponse(
            content=content,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached,
            model=self.model,
            cost_usd=estimate_cost(self.model, input_tokens, output_tokens, cached),
        )


DEFAULT_ANTHROPIC_MODEL = "claude-opus-5-5"
# Thinking is always on for the current Claude models and its tokens count toward
# max_tokens. Output is billed only as it is generated, so a roomy ceiling costs
# nothing extra and avoids a truncated change set.
ANTHROPIC_MIN_MAX_TOKENS = 32_000
_ANTHROPIC_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    """Claude through the Messages API.

    The system prompt is the stable prefix (role skill, contract, seeded source,
    tests), so it carries a ``cache_control`` breakpoint. The user turn varies.
    Requests stream so a long Dev reply does not hit an HTTP timeout. Server-side
    refusal fallbacks are on (``fallbacks: "default"``).
    """

    name = "anthropic"

    def __init__(
        self,
        *,
        model: str | None = None,
        client: Any | None = None,
        max_output_tokens: int = LIVE_MAX_OUTPUT_TOKENS,
        request_timeout_s: float = 900,
        effort: str | None = None,
    ) -> None:
        if client is None:
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise ProviderError("ANTHROPIC_API_KEY is not set. Use --provider mock to run offline.")
            import anthropic

            client = anthropic.Anthropic(timeout=request_timeout_s, max_retries=4)
        self._client = client
        self.model = model or os.environ.get("ANTHROPIC_MODEL") or DEFAULT_ANTHROPIC_MODEL
        self.max_output_tokens = max_output_tokens
        self.effort = effort

    def _params(self, request: CompletionRequest) -> dict[str, Any]:
        limit = request.max_output_tokens or self.max_output_tokens
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max(limit, ANTHROPIC_MIN_MAX_TOKENS),
            "system": [
                {
                    "type": "text",
                    "text": request.system,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            "messages": [{"role": "user", "content": request.user}],
            "betas": [_ANTHROPIC_FALLBACK_BETA],
            "fallbacks": "default",
        }
        if self.effort:
            params["output_config"] = {"effort": self.effort}
        return params

    def complete(self, request: CompletionRequest) -> CompletionResponse:
        with self._client.beta.messages.stream(**self._params(request)) as stream:
            message = stream.get_final_message()
        stop = str(getattr(message, "stop_reason", "") or "")
        if stop == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None) if details is not None else None
            raise ProviderError(f"anthropic declined the {request.role} request (category {category or 'unknown'})")
        content = "".join(
            str(getattr(block, "text", "") or "")
            for block in (getattr(message, "content", None) or [])
            if getattr(block, "type", "") == "text"
        ).strip()
        usage = getattr(message, "usage", None)
        uncached = int(getattr(usage, "input_tokens", 0) or 0)
        read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        written = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        input_tokens = uncached + read + written
        if input_tokens == 0 and output_tokens == 0:
            input_tokens = _tokens(request.system + request.user)
            output_tokens = _tokens(content)
        served = str(getattr(message, "model", "") or self.model)
        return CompletionResponse(
            content=content,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=read,
            cache_write_tokens=written,
            model=served,
            cost_usd=estimate_cost(served, input_tokens, output_tokens, read, written),
            finish_reason="length" if stop == "max_tokens" else stop,
        )


ClaudeRunner = Any  # callable(args: list[str], stdin: str, timeout_s: float) -> str


def _run_claude_cli(args: list[str], stdin: str, timeout_s: float) -> str:
    """Run ``claude -p`` in an empty temp dir so no project settings or memory load."""
    # Drop API credentials so the CLI uses the signed-in Claude login.
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    with tempfile.TemporaryDirectory(prefix="flowsmith-claude-") as work:
        try:
            done = subprocess.run(
                args,
                input=stdin,
                capture_output=True,
                text=True,
                cwd=work,
                env=env,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ProviderError(f"claude CLI timed out after {timeout_s:.0f}s") from exc
        except FileNotFoundError as exc:
            raise ProviderError("claude CLI not found on PATH. Install Claude Code or use --provider mock.") from exc
    if not done.stdout.strip():
        tail = (done.stderr or "").strip()[-300:]
        raise ProviderError(f"claude CLI exited {done.returncode} with no output: {tail}")
    return done.stdout


class ClaudeCodeProvider:
    """Claude through the signed-in ``claude`` CLI (``claude -p``). No API key needed.

    The CLI runs headless with no tools, no MCP servers, no settings, and a
    replaced system prompt, so each call is a single plain completion.
    """

    name = "claude-code"

    def __init__(
        self,
        *,
        model: str | None = None,
        runner: ClaudeRunner | None = None,
        request_timeout_s: float = 900,
        effort: str | None = None,
        binary: str | None = None,
    ) -> None:
        self.model = model or os.environ.get("ANTHROPIC_MODEL") or DEFAULT_ANTHROPIC_MODEL
        self.request_timeout_s = request_timeout_s
        self.effort = effort
        self._binary = binary or shutil.which("claude") or "claude"
        self._runner = runner

    def _args(self, system_file: str) -> list[str]:
        args = [
            self._binary,
            "-p",
            "--output-format",
            "json",
            "--model",
            self.model,
            "--system-prompt-file",
            system_file,
            "--tools",
            "",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--setting-sources",
            "",
        ]
        if self.effort:
            args += ["--effort", self.effort]
        return args

    def complete(self, request: CompletionRequest) -> CompletionResponse:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as handle:
            handle.write(request.system)
            system_file = handle.name
        try:
            run = self._runner or _run_claude_cli
            raw = run(self._args(system_file), request.user, self.request_timeout_s)
        finally:
            Path(system_file).unlink(missing_ok=True)
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderError(f"claude CLI returned non-JSON output: {raw[:200]!r}") from exc
        if payload.get("is_error"):
            reason = payload.get("api_error_status") or payload.get("subtype") or "error"
            raise ProviderError(f"claude CLI failed for {request.role}: {reason}: {str(payload.get('result'))[:200]}")
        stop = str(payload.get("stop_reason") or "")
        if stop == "refusal":
            raise ProviderError(f"claude declined the {request.role} request")
        content = str(payload.get("result") or "").strip()
        usage = payload.get("usage") or {}
        uncached = int(usage.get("input_tokens") or 0)
        read = int(usage.get("cache_read_input_tokens") or 0)
        written = int(usage.get("cache_creation_input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        input_tokens = uncached + read + written
        if input_tokens == 0 and output_tokens == 0:
            input_tokens = _tokens(request.system + request.user)
            output_tokens = _tokens(content)
        return CompletionResponse(
            content=content,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=read,
            cache_write_tokens=written,
            model=self.model,
            cost_usd=estimate_cost(self.model, input_tokens, output_tokens, read, written),
            finish_reason="length" if stop == "max_tokens" else stop,
        )


DEFAULT_OLLAMA_MODEL = "llama3.2"
DEFAULT_OLLAMA_HOST = "http://localhost:11434"


def ollama_base_url(host: str) -> str:
    text = host.rstrip("/")
    if text.endswith("/v1"):
        return text
    return text + "/v1"


def ollama_chat_url(host: str) -> str:
    """Native Ollama chat endpoint. ``format`` there is the JSON schema."""
    text = host.rstrip("/")
    if text.endswith("/v1"):
        text = text[: -len("/v1")]
    return text + "/api/chat"


def _openai_chat(
    *,
    base_url: str,
    api_key: str | None,
    model: str,
    request: CompletionRequest,
    transport: Transport,
    max_output_tokens: int | None,
    provider_name: str,
    num_ctx: int | None = None,
    keep_alive: str | None = None,
    request_timeout_s: float | None = None,
) -> CompletionResponse:
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": request.system},
            {"role": "user", "content": request.user},
        ],
    }
    limit = request.max_output_tokens or max_output_tokens
    if limit is not None:
        payload["max_tokens"] = limit
    if provider_name == "ollama":
        options: dict[str, Any] = {"num_ctx": num_ctx if num_ctx is not None else 16384}
        if limit is not None:
            options["num_predict"] = limit
        payload["options"] = options
        payload["keep_alive"] = keep_alive or "30m"
        payload["timeout"] = int(request_timeout_s if request_timeout_s is not None else 600)
        payload["stream"] = True
        payload["format"] = request.response_schema or {"type": "object"}
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if provider_name == "ollama":
        url = ollama_chat_url(base_url)
    else:
        url = f"{base_url.rstrip('/')}/chat/completions"
    body = transport(url, headers, payload)
    content = _message_content(body)
    body_usage = _usage(body)
    finish = str(body.get("finish_reason") or "")
    choices = body.get("choices") or []
    if not finish and choices and isinstance(choices[0], dict):
        finish = str(choices[0].get("finish_reason") or "")
    if not content:
        raise ProviderError(f"{provider_name} returned an empty completion")
    input_tokens, output_tokens, cached = parse_openai_usage(body_usage)
    if input_tokens == 0 and output_tokens == 0:
        input_tokens = _tokens(request.system + request.user)
        output_tokens = _tokens(content)
    cost = 0.0 if provider_name == "ollama" else estimate_cost(model, input_tokens, output_tokens, cached)
    return CompletionResponse(
        content=content,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached,
        model=model,
        cost_usd=cost,
        finish_reason=finish,
    )


class OllamaProvider:
    """Local OpenAI-compatible endpoint. No API key."""

    name = "ollama"

    def __init__(
        self,
        *,
        model: str | None = None,
        host: str | None = None,
        transport: Transport | None = None,
        max_output_tokens: int = LIVE_MAX_OUTPUT_TOKENS,
        request_timeout_s: float = 600,
        num_ctx: int = 16384,
        keep_alive: str = "30m",
    ) -> None:
        self.model = model or os.environ.get("OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL
        self.base_url = ollama_base_url(host or os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_HOST)
        self.max_output_tokens = max_output_tokens
        self.request_timeout_s = request_timeout_s
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive
        if transport is None:
            self._transport = lambda url, headers, payload: _http_post(url, headers, payload, timeout=request_timeout_s)
        else:
            self._transport = transport

    def complete(self, request: CompletionRequest) -> CompletionResponse:
        try:
            return _openai_chat(
                base_url=self.base_url,
                api_key=None,
                model=self.model,
                request=request,
                transport=self._transport,
                max_output_tokens=self.max_output_tokens,
                provider_name=self.name,
                num_ctx=self.num_ctx,
                keep_alive=self.keep_alive,
                request_timeout_s=self.request_timeout_s,
            )
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise ProviderError(f"model not found: {self.model}") from exc
            raise


def build_provider(
    name: str | None,
    project_root: Path,
    *,
    model: str | None = None,
    ollama_host: str | None = None,
    max_output_tokens: int = LIVE_MAX_OUTPUT_TOKENS,
    request_timeout_s: float | None = None,
    num_ctx: int | None = None,
    keep_alive: str | None = None,
) -> LLMProvider:
    selected = (name or os.environ.get("FLOWSMITH_PROVIDER") or os.environ.get("FLOWSITH_PROVIDER") or "mock").lower()
    if selected == "mock":
        return MockProvider(project_root)
    if selected == "openai":
        return OpenAIProvider()
    if selected == "anthropic":
        return AnthropicProvider(
            model=model,
            max_output_tokens=max_output_tokens,
            request_timeout_s=900 if request_timeout_s is None else request_timeout_s,
        )
    if selected == "claude-code":
        return ClaudeCodeProvider(
            model=model,
            request_timeout_s=900 if request_timeout_s is None else request_timeout_s,
        )
    if selected == "ollama":
        return OllamaProvider(
            model=model,
            host=ollama_host,
            max_output_tokens=max_output_tokens,
            request_timeout_s=600 if request_timeout_s is None else request_timeout_s,
            num_ctx=16384 if num_ctx is None else num_ctx,
            keep_alive=keep_alive or "30m",
        )
    raise ProviderError(f"unknown provider {selected!r}. Choose mock, claude-code, anthropic, openai, or ollama.")
