"""Live-model prompts, prices, keys and dry runs, without calling a model."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from flowsmith.catalog import SCENARIOS
from flowsmith.cli import app
from flowsmith.live import coder_system, coder_user, estimate_live_call, seed_missing_dependencies, truncate_pytest
from flowsmith.models import CompletionRequest, SpecDoc
from flowsmith.policy import find_repo_root
from flowsmith.providers import (
    DEFAULT_ANTHROPIC_MODEL,
    AnthropicProvider,
    OllamaProvider,
    ProviderError,
    estimate_cost,
)
from flowsmith.skills import load_skills

runner = CliRunner()


def _spec() -> SpecDoc:
    return SpecDoc(
        id="staging_ingest",
        title="Stage extracts",
        skills=["python-pipeline", "pytest-writer"],
        sample_sql="SELECT 1",
        body="Add warehouse/staging.py and check columns.",
        path="specs/01_staging_ingest.md",
    )


def test_coder_system_is_stable_and_omits_the_repo() -> None:
    root = find_repo_root()
    skills = load_skills(root / "skills", ["python-pipeline", "sql-quality", "pytest-writer"])
    first = coder_system(skills)
    second = coder_system(list(reversed(skills)))
    assert first == second
    assert "pytest-writer" not in first
    assert "python-pipeline" in first
    assert "Synthetic event stream" not in first
    user = coder_user(_spec(), ["warehouse/staging.py"], "Load the CSVs.", "")
    assert "warehouse/staging.py" in user
    assert "Synthetic event stream" not in user
    assert _spec().body in user


def test_truncate_pytest_keeps_collection_importerror() -> None:
    output = "\n".join(
        [
            "ImportError while loading conftest.",
            "tests/test_staging.py:6: in <module>",
            "    from warehouse.sqlutil import connect",
            "E   ImportError: cannot import name 'connect' from 'warehouse.sqlutil'",
        ]
    )
    excerpt = truncate_pytest(output)
    assert "cannot import name 'connect'" in excerpt
    assert "from warehouse.sqlutil import connect" in excerpt
    assert "FAILED" not in excerpt


def test_truncate_pytest_keeps_failures_only() -> None:
    output = "\n".join(
        [
            "....F",
            "=================================== FAILURES ===================================",
            "E   assert 1 == 2",
            "tests/test_staging.py:12: AssertionError",
            "=========================== short test summary info ============================",
            "FAILED tests/test_staging.py::test_stage_all_counts_known_extracts",
        ]
    )
    excerpt = truncate_pytest(output)
    assert "...." not in excerpt
    assert "assert 1 == 2" in excerpt
    assert "FAILED tests/test_staging.py" in excerpt
    assert len(truncate_pytest("E " + ("x" * 5000), limit=100)) <= 120


def test_anthropic_requires_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider()


def test_opus_5_5_price_is_four_and_twenty_dollars_per_million() -> None:
    assert estimate_cost(DEFAULT_ANTHROPIC_MODEL, 1_000_000, 1_000_000) == 24.0


def test_ollama_404_says_the_model_was_not_found() -> None:
    import io
    import urllib.error

    def transport(url: str, headers: dict[str, str], payload: dict[str, object]) -> dict[str, object]:
        del headers, payload
        raise urllib.error.HTTPError(url, 404, "Not Found", hdrs=None, fp=io.BytesIO(b""))

    provider = OllamaProvider(model="missing-model", host="http://127.0.0.1:11434", transport=transport)
    with pytest.raises(ProviderError, match="model not found: missing-model"):
        provider.complete(CompletionRequest(role="dev", system="s", user="u", scenario="staging_ingest", iteration=1))


def test_ollama_has_no_key_and_a_configurable_host() -> None:
    seen: dict[str, object] = {}

    def transport(url: str, headers: dict[str, str], payload: dict[str, object]) -> dict[str, object]:
        seen["url"] = url
        seen["headers"] = headers
        seen["model"] = payload["model"]
        return {
            "choices": [{"message": {"content": "{}"}}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 1},
        }

    provider = OllamaProvider(model="llama3.2", host="http://127.0.0.1:11434", transport=transport)
    response = provider.complete(
        CompletionRequest(role="coder", system="s", user="u", scenario="staging_ingest", iteration=1)
    )
    assert seen["url"] == "http://127.0.0.1:11434/api/chat"
    assert "Authorization" not in seen["headers"]
    assert response.cost_usd == 0.0
    assert response.model == "llama3.2"


def test_dry_run_does_not_require_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    result = runner.invoke(app, ["eval", "--provider", "anthropic", "--spec", "staging_ingest", "--dry-run"])
    assert result.exit_code == 0, result.stdout
    assert "no model was called" in result.stdout
    assert "staging_ingest" in result.stdout


def test_seed_copies_only_missing_dependencies(tmp_path: Path) -> None:
    reference = find_repo_root() / "examples" / "northwind"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    copied = seed_missing_dependencies(workspace, reference, "facts_and_late_arrivals", set())
    assert "warehouse/staging.py" in copied
    assert "warehouse/dims.py" in copied
    assert (workspace / "warehouse" / "facts.py").exists() is False
    again = seed_missing_dependencies(
        workspace,
        reference,
        "facts_and_late_arrivals",
        {"staging_ingest", "conformed_dimensions", "facts_and_late_arrivals"},
    )
    assert "warehouse/staging.py" not in again


def test_estimate_does_not_include_max_output_in_the_prompt() -> None:
    root = find_repo_root()
    spec = _spec()
    skills = load_skills(root / "skills", spec.skills)
    row = estimate_live_call(spec, skills, SCENARIOS["staging_ingest"], 4096)
    assert row["max_output_tokens"] == 4096
    assert int(row["input_tokens_estimate"]) < int(row["upper_bound_tokens"])


@pytest.mark.skipif(os.environ.get("FLOWSMITH_LIVE") != "1", reason="set FLOWSMITH_LIVE=1 to call a live model")
def test_optional_live_anthropic_round_trip() -> None:
    provider = AnthropicProvider()
    response = provider.complete(
        CompletionRequest(
            role="coder",
            system="Reply with JSON.",
            user='{"ping": true}',
            scenario="staging_ingest",
            iteration=1,
        )
    )
    assert response.content
