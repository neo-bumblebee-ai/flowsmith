"""Shared run helpers. The six-role sequence lives in ``flowsmith.team``."""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from pydantic import BaseModel

from flowsmith.catalog import generated_paths
from flowsmith.guardrails import (
    check_diff_size,
    check_path,
    check_secrets,
)
from flowsmith.lessons import Lessons
from flowsmith.mcp_client import ToolError, WorkspaceClient
from flowsmith.models import (
    CompletionRequest,
    GuardrailDecision,
    SpecDoc,
    SpecReport,
)
from flowsmith.parsing import ModelOutputError, parse_model, scrub_preview
from flowsmith.policy import Policy
from flowsmith.providers import LLMProvider
from flowsmith.tracing import Tracer


class ModelCall:
    """One parsed model reply plus the usage the persona line reports."""

    def __init__(
        self,
        parsed: BaseModel,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        model: str = "",
        provider: str = "",
        seconds: float = 0.0,
        cached_input_tokens: int = 0,
        finish_reason: str = "",
    ) -> None:
        self.parsed = parsed
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cost_usd = cost_usd
        self.model = model
        self.provider = provider
        self.seconds = seconds
        self.cached_input_tokens = cached_input_tokens
        self.finish_reason = finish_reason


class BudgetExceeded(Exception):
    def __init__(self, kind: str, reason: str) -> None:
        super().__init__(reason)
        self.kind = kind


class Budget:
    def __init__(self, policy: Policy) -> None:
        self.policy = policy
        self.steps = 0
        self.tokens = 0
        self.plan_tokens = 0
        self.phase = "build"
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_input_tokens = 0
        self.cache_write_tokens = 0
        self.cost = 0.0

    def begin_step(self, *, model_call: bool = False) -> None:
        """Gate a step. Token and cost caps gate only new model calls.

        A reply that pushed spend over a cap is already paid for, so its files are
        still written and tested; the next model call is what gets refused.
        """
        if self.steps >= self.policy.max_steps:
            raise BudgetExceeded("budget_steps", f"step budget {self.policy.max_steps} is exhausted")
        if model_call:
            self.check_spend()
        self.steps += 1

    def check_spend(self) -> None:
        used, limit, label = self._token_cap()
        if used >= limit:
            raise BudgetExceeded("budget_tokens", f"{label} {limit} is exhausted")
        if self.cost >= self.policy.max_cost_usd:
            raise BudgetExceeded("budget_cost", f"cost budget {self.policy.max_cost_usd} is exhausted")

    def charge(
        self,
        input_tokens: int,
        output_tokens: int,
        cost: float,
        cached_input_tokens: int = 0,
        cache_write_tokens: int = 0,
    ) -> None:
        self.input_tokens += input_tokens
        self.cache_write_tokens += cache_write_tokens
        self.output_tokens += output_tokens
        self.cached_input_tokens += cached_input_tokens
        self.cost += cost
        # Cache reads are tracked and priced but do not spend the token budget, so a
        # cached Dev prefix does not use up the budget. Cache writes still count.
        spent = max(0, input_tokens - cached_input_tokens) + output_tokens
        if self.phase == "plan":
            self.plan_tokens += spent
        else:
            self.tokens += spent

    def _token_cap(self) -> tuple[int, int, str]:
        if self.phase == "plan":
            return self.plan_tokens, self.policy.plan_token_budget, "plan token budget"
        return self.tokens, self.policy.max_tokens, "token budget"


def copy_skeleton(source: Path, dest: Path) -> None:
    """Copy the Northwind tree without the files the specs are supposed to write."""
    skip = generated_paths()
    if dest.exists():
        shutil.rmtree(dest)
    for path in source.rglob("*"):
        relative = path.relative_to(source)
        if any(part in {".git", "__pycache__", ".pytest_cache", ".venv"} for part in relative.parts):
            continue
        rel = relative.as_posix()
        if path.is_dir():
            continue
        if rel in skip:
            continue
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def _log(decision: GuardrailDecision) -> None:
    if decision.fired:
        print(
            json.dumps(
                {
                    "event": "guardrail",
                    "name": decision.name,
                    "allowed": decision.allowed,
                    "reason": decision.reason,
                }
            ),
            file=sys.stderr,
        )


async def _tool(
    client: WorkspaceClient,
    tracer: Tracer,
    budget: Budget,
    name: str,
    arguments: dict[str, object],
    iteration: int | None,
) -> str:
    budget.begin_step()
    started = time.perf_counter()
    try:
        text = await client.call(name, arguments)
        ok = True
    except ToolError as exc:
        text = str(exc)
        ok = False
    tracer.event(
        "tool",
        name,
        ok=ok,
        iteration=iteration,
        step=True,
        duration_ms=(time.perf_counter() - started) * 1000,
        detail={"preview": text[:500]},
    )
    if not ok:
        raise ToolError(text)
    return text


def _complete(
    provider: LLMProvider,
    tracer: Tracer,
    budget: Budget,
    request: CompletionRequest,
    model: type[BaseModel],
) -> ModelCall:
    last_error: Exception | None = None
    last_response = None
    last_elapsed = 0.0
    for _attempt in range(2):
        budget.begin_step(model_call=True)
        started = time.perf_counter()
        response = provider.complete(request)
        elapsed = time.perf_counter() - started
        last_elapsed = elapsed
        budget.charge(
            response.input_tokens,
            response.output_tokens,
            response.cost_usd,
            response.cached_input_tokens,
            response.cache_write_tokens,
        )
        last_response = response
        try:
            parsed = parse_model(response.content, model)
        except (ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            tracer.event(
                "llm",
                request.role,
                ok=False,
                iteration=request.iteration,
                step=True,
                tokens_in=response.input_tokens,
                tokens_out=response.output_tokens,
                cached_input_tokens=response.cached_input_tokens,
                cost_usd=response.cost_usd,
                duration_ms=(time.perf_counter() - started) * 1000,
                detail={"error": str(exc)},
            )
            request = request.model_copy(
                update={
                    "user": request.user
                    + f"\n\nThe previous reply was invalid JSON: {exc}\n"
                    + "Return one JSON object. Fields typed as strings must be strings, not objects or lists."
                }
            )
            continue
        tracer.event(
            "llm",
            request.role,
            ok=True,
            iteration=request.iteration,
            step=True,
            tokens_in=response.input_tokens,
            tokens_out=response.output_tokens,
            cached_input_tokens=response.cached_input_tokens,
            cost_usd=response.cost_usd,
            duration_ms=(time.perf_counter() - started) * 1000,
            detail={
                "cached_input_tokens": response.cached_input_tokens,
                "uncached_input_tokens": max(0, response.input_tokens - response.cached_input_tokens),
                "provider": getattr(provider, "name", ""),
                "model": response.model,
            },
        )
        return ModelCall(
            parsed,
            response.input_tokens,
            response.output_tokens,
            response.cost_usd,
            model=response.model,
            provider=getattr(provider, "name", ""),
            seconds=elapsed,
            cached_input_tokens=response.cached_input_tokens,
            finish_reason=response.finish_reason,
        )
    preview = scrub_preview(last_response.content) if last_response is not None else ""
    finish = last_response.finish_reason if last_response is not None else ""
    raise ModelOutputError(
        f"{request.role} did not return valid JSON: {last_error}",
        preview=preview,
        finish_reason=finish,
        input_tokens=0 if last_response is None else last_response.input_tokens,
        output_tokens=0 if last_response is None else last_response.output_tokens,
        cached=0 if last_response is None else last_response.cached_input_tokens,
        seconds=last_elapsed,
        cost_usd=0.0 if last_response is None else last_response.cost_usd,
    )


async def run_spec(
    spec: SpecDoc,
    *,
    workspace: Path,
    policy: Policy,
    policy_path: Path,
    provider: LLMProvider,
    skills_dir: Path,
    lessons: Lessons,
    out_dir: Path,
    project_root: Path,
    dev_playbook: bool = False,
    max_dev_attempts: int = 3,
    review: bool = False,
) -> tuple[SpecReport, list[GuardrailDecision]]:
    """Run one spec through Riya, Ava, Dev, Tess, Dex, and Leo."""
    from flowsmith.team import run_team

    return await run_team(
        spec,
        workspace=workspace,
        policy=policy,
        policy_path=policy_path,
        provider=provider,
        skills_dir=skills_dir,
        lessons=lessons,
        out_dir=out_dir,
        reference=project_root / "examples" / "northwind",
        live=False,
        max_output_tokens=4096,
        dev_playbook=dev_playbook,
        max_dev_attempts=max_dev_attempts,
        review=review,
    )


async def _write_one(
    client: WorkspaceClient,
    tracer: Tracer,
    budget: Budget,
    policy: Policy,
    workspace: Path,
    path: str,
    content: str,
    iteration: int,
    written_bytes: int,
) -> tuple[bool, list[str], int]:
    notes: list[str] = []
    for item in (
        check_path(policy, workspace, path, write=True),
        check_secrets(policy, content, label=path),
        check_diff_size(policy, written_bytes, len(content.encode("utf-8"))),
    ):
        item.iteration = iteration
        tracer.event(
            "guardrail",
            item.name,
            ok=item.allowed,
            iteration=iteration,
            detail=item.model_dump(),
        )
        _log(item)
        if not item.allowed:
            notes.append(item.reason)
            return False, notes, written_bytes
    await _tool(client, tracer, budget, "write_file", {"path": path, "content": content}, iteration)
    return True, notes, written_bytes + len(content.encode("utf-8"))
