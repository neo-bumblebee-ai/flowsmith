"""Provider and model settings per role, from flags and TOML."""

from __future__ import annotations

import json

import pytest

from flowsmith.models import CompletionRequest, RequirementsDoc
from flowsmith.policy import find_repo_root
from flowsmith.providers import DEFAULT_ANTHROPIC_MODEL, LIVE_MAX_OUTPUT_TOKENS, ProviderError
from flowsmith.role_config import (
    DEFAULT_OLLAMA_MODEL,
    apply_dev_model,
    apply_plan_review,
    apply_role_overrides,
    build_role_providers,
    load_role_config,
    results_filename,
    uses_provider,
)
from flowsmith.roles import persona_line


def test_ollama_request_sends_num_ctx_timeout_and_keep_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    config = load_role_config(find_repo_root() / "flowsmith.ollama.toml")
    assert config.request_timeout_s == 600
    assert config.num_ctx == 16384
    assert config.keep_alive == "30m"
    assert config.anthropic_request_timeout_s == 900
    seen: list[dict[str, object]] = []

    def transport(url: str, headers: dict[str, str], payload: dict[str, object]) -> dict[str, object]:
        seen.append({"url": url, "payload": payload})
        return {
            "choices": [{"message": {"content": json.dumps({"summary": "ok"})}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        }

    providers = build_role_providers(config, find_repo_root(), transport=transport)
    schema = RequirementsDoc.model_json_schema()
    request = CompletionRequest(
        role="riya",
        system="s",
        user="u",
        scenario="staging_ingest",
        iteration=0,
        response_schema=schema,
    )
    providers["riya"].complete(request)
    ollama = seen[0]["payload"]
    assert isinstance(ollama, dict)
    assert seen[0]["url"] == "http://localhost:11434/api/chat"
    assert ollama["options"]["num_ctx"] == 16384  # type: ignore[index]
    assert ollama["options"]["num_predict"] == LIVE_MAX_OUTPUT_TOKENS  # type: ignore[index]
    assert ollama["keep_alive"] == "30m"
    assert ollama["timeout"] == 600
    assert ollama["stream"] is True
    assert ollama["format"] == schema
    assert ollama["format"]["properties"]["grain"]["type"] == "string"  # type: ignore[index]
    assert ollama["format"]["properties"]["summary"]["type"] == "string"  # type: ignore[index]
    assert len(seen) == 1
    assert providers["riya"].request_timeout_s == 600  # type: ignore[attr-defined]
    assert providers["dev"].name == "claude-code"
    assert providers["dev"].model == DEFAULT_ANTHROPIC_MODEL


def test_live_defaults_are_claude() -> None:
    config = load_role_config(find_repo_root() / "flowsmith.toml")
    assert config.ollama_host == "http://localhost:11434/v1"
    assert config.anthropic_request_timeout_s == 900
    for role in ("riya", "ava", "dev", "tess", "dex", "leo"):
        assert config.roles[role].provider == "claude-code"
        assert config.roles[role].model == DEFAULT_ANTHROPIC_MODEL
    assert uses_provider(config, "claude-code")
    assert not uses_provider(config, "ollama")
    profile = load_role_config(find_repo_root() / "flowsmith.ollama.toml")
    for role in ("riya", "ava", "tess", "dex", "leo"):
        assert profile.roles[role].provider == "ollama"
        assert profile.roles[role].model == DEFAULT_OLLAMA_MODEL
    assert profile.roles["dev"].provider == "claude-code"


def test_ollama_only_override_does_not_need_an_anthropic_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    overrides = [f"{role}=ollama" for role in ("riya", "ava", "dev", "tess", "dex", "leo")]
    config = apply_role_overrides(load_role_config(find_repo_root() / "flowsmith.toml"), overrides, [])
    assert not uses_provider(config, "claude-code")
    providers = build_role_providers(config, find_repo_root(), transport=lambda *_a, **_k: {})
    assert providers["dev"].name == "ollama"
    assert providers["dev"].model == DEFAULT_OLLAMA_MODEL
    assert providers["riya"].name == "ollama"
    assert providers["dex"].model == DEFAULT_OLLAMA_MODEL
    assert results_filename(config) == f"eval-results-ollama-{DEFAULT_OLLAMA_MODEL.replace(':', '-')}.json"


def test_explicit_role_model_survives_a_provider_override() -> None:
    config = apply_role_overrides(
        load_role_config(find_repo_root() / "flowsmith.toml"),
        ["dev=ollama"],
        ["dev=custom-coder"],
    )
    assert config.roles["dev"].provider == "ollama"
    assert config.roles["dev"].model == "custom-coder"


def test_mixed_results_file_names_every_role() -> None:
    config = load_role_config(find_repo_root() / "flowsmith.toml")
    assert results_filename(config) == f"eval-results-claude-code-{DEFAULT_ANTHROPIC_MODEL}.json"
    mixed = load_role_config(find_repo_root() / "flowsmith.ollama.toml")
    name = results_filename(mixed)
    assert name.startswith("eval-results-riya-ollama-")
    assert f"dev-claude-code-{DEFAULT_ANTHROPIC_MODEL}" in name


def test_dev_model_override_replaces_the_toml_model() -> None:
    config = load_role_config(find_repo_root() / "flowsmith.toml")
    updated = apply_dev_model(config, "claude-sonnet-5-5")
    assert updated.roles["dev"].model == "claude-sonnet-5-5"
    assert updated.roles["riya"].model == config.roles["riya"].model
    assert apply_dev_model(config, None).roles["dev"].model == DEFAULT_ANTHROPIC_MODEL


def test_mixed_providers_use_separate_fake_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    seen: list[dict[str, object]] = []

    def transport(url: str, headers: dict[str, str], payload: dict[str, object]) -> dict[str, object]:
        seen.append({"url": url, "headers": headers, "model": payload["model"]})
        return {
            "choices": [{"message": {"content": json.dumps({"summary": "ok", "files": []})}}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 1},
        }

    claude_seen: dict[str, object] = {}

    def runner(args: list[str], stdin: str, timeout_s: float) -> str:
        claude_seen["args"] = args
        claude_seen["stdin"] = stdin
        return json.dumps(
            {
                "type": "result",
                "is_error": False,
                "stop_reason": "end_turn",
                "result": json.dumps({"summary": "ok", "files": []}),
                "usage": {"input_tokens": 4, "output_tokens": 1},
            }
        )

    config = load_role_config(find_repo_root() / "flowsmith.ollama.toml")
    providers = build_role_providers(config, find_repo_root(), transport=transport)
    providers["dev"]._runner = runner  # type: ignore[attr-defined]
    request = CompletionRequest(role="riya", system="s", user="u", scenario="staging_ingest", iteration=0)
    riya = providers["riya"].complete(request)
    dev = providers["dev"].complete(request.model_copy(update={"role": "dev"}))
    assert seen[0]["url"] == "http://localhost:11434/api/chat"
    assert seen[0]["model"] == DEFAULT_OLLAMA_MODEL
    assert "Authorization" not in seen[0]["headers"]
    assert riya.cost_usd == 0
    assert len(seen) == 1
    args = claude_seen["args"]
    assert isinstance(args, list)
    assert args[args.index("--model") + 1] == DEFAULT_ANTHROPIC_MODEL
    assert claude_seen["stdin"] == "u"
    assert dev.cost_usd > 0
    line = persona_line(
        "dev",
        "code written, 2 files",
        riya.input_tokens + riya.output_tokens,
        0,
        "ollama",
        DEFAULT_OLLAMA_MODEL,
    )
    assert f"Dev (Developer, ollama/{DEFAULT_OLLAMA_MODEL})" in line
    assert "$0.0000" in line


def test_plan_review_provider_adds_one_client_and_leaves_roles_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    from flowsmith.team import _reviewer_provider

    config = load_role_config(find_repo_root() / "flowsmith.toml")
    assert config.plan_review is None
    assert apply_plan_review(config, None, None) is config
    updated = apply_plan_review(config, "ollama", None)
    assert updated.plan_review is not None
    assert updated.plan_review.provider == "ollama"
    assert updated.plan_review.model == DEFAULT_OLLAMA_MODEL
    assert updated.roles == config.roles
    assert uses_provider(updated, "ollama")
    local = DEFAULT_OLLAMA_MODEL.replace(":", "-")
    expected = f"eval-results-claude-code-{DEFAULT_ANTHROPIC_MODEL}_plan-review-ollama-{local}.json"
    assert results_filename(updated) == expected
    providers = build_role_providers(updated, find_repo_root(), transport=lambda *_a, **_k: {})
    assert providers["plan_review"].name == "ollama"
    assert providers["dex"].name == "claude-code"
    for role in ("riya", "dev", "dex", "leo"):
        assert _reviewer_provider(providers, role) is providers["plan_review"]
    plain = build_role_providers(config, find_repo_root())
    assert "plan_review" not in plain
    assert _reviewer_provider(plain, "leo") is plain["leo"]
    haiku = apply_plan_review(config, "claude-code", "claude-haiku-5-5")
    assert haiku.plan_review is not None and haiku.plan_review.model == "claude-haiku-5-5"
    with pytest.raises(ProviderError):
        apply_plan_review(config, None, "claude-haiku-5-5")


def test_plan_review_table_in_toml(tmp_path) -> None:
    path = tmp_path / "flowsmith.toml"
    path.write_text('[plan_review]\nprovider = "ollama"\n', encoding="utf-8")
    config = load_role_config(path)
    assert config.plan_review is not None
    assert config.plan_review.model == DEFAULT_OLLAMA_MODEL
