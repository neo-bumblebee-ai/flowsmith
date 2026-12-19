"""Per-role provider and model settings for a live eval."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

from pydantic import BaseModel, Field

from flowsmith.aliases import canonical_role, canonical_skill
from flowsmith.providers import (
    DEFAULT_ANTHROPIC_MODEL,
    LIVE_MAX_OUTPUT_TOKENS,
    LLMProvider,
    OllamaProvider,
    ProviderError,
    build_provider,
)

ROLES = ("riya", "ava", "dev", "tess", "dex", "leo")
DEFAULT_OLLAMA_MODEL = "qwen2.5-coder:14b"
DEFAULT_OLLAMA_LIVE_HOST = "http://localhost:11434/v1"


class RoleChoice(BaseModel):
    provider: str
    model: str
    skill: str = ""


class RoleConfig(BaseModel):
    ollama_host: str = DEFAULT_OLLAMA_LIVE_HOST
    roles: dict[str, RoleChoice] = Field(default_factory=dict)
    request_timeout_s: int = 600
    num_ctx: int = 16384
    keep_alive: str = "30m"
    anthropic_request_timeout_s: int = 900
    # Optional: one provider for all four LLM plan reviewers (Riya, Dev, Dex, Leo). None keeps each role's own.
    plan_review: RoleChoice | None = None


def default_role_config() -> RoleConfig:
    """Every role calls Claude through the signed-in claude CLI. Ollama stays in flowsmith.ollama.toml."""
    claude = RoleChoice(provider="claude-code", model=DEFAULT_ANTHROPIC_MODEL)
    roles = {name: claude.model_copy() for name in ROLES}
    return RoleConfig(ollama_host=DEFAULT_OLLAMA_LIVE_HOST, roles=roles)


def load_role_config(path: Path | None) -> RoleConfig:
    """Load flowsmith.toml over the built-in live defaults. Missing file keeps the defaults."""
    config = default_role_config()
    if path is None or not path.is_file():
        return config
    loaded = tomllib.loads(path.read_text(encoding="utf-8"))
    ollama = loaded.get("ollama") or {}
    host = str(ollama.get("host") or config.ollama_host)
    if os.environ.get("OLLAMA_HOST"):
        host = os.environ["OLLAMA_HOST"]
    roles = dict(config.roles)
    table = loaded.get("roles") or {}
    normalized: dict[str, dict] = {}
    for raw_name, item in table.items():
        name = canonical_role(str(raw_name))
        if name in ROLES and isinstance(item, dict):
            normalized[name] = item
    for raw_name, item in table.items():
        if raw_name in ROLES and isinstance(item, dict):
            normalized[raw_name] = item
    for name in ROLES:
        item = normalized.get(name) or {}
        current = roles[name]
        roles[name] = RoleChoice(
            provider=str(item.get("provider") or current.provider),
            model=str(item.get("model") or current.model),
            skill=canonical_skill(str(item.get("skill") or current.skill)),
        )
    models = loaded.get("models") or {}
    if not isinstance(models, dict):
        models = {}
    review = loaded.get("plan_review") or {}
    plan_review = None
    if isinstance(review, dict) and review.get("provider"):
        review_provider = str(review["provider"])
        plan_review = RoleChoice(
            provider=review_provider,
            model=str(review.get("model") or default_model_for(review_provider) or ""),
        )
    return RoleConfig(
        ollama_host=host,
        roles=roles,
        request_timeout_s=int(models.get("request_timeout_s") or config.request_timeout_s),
        num_ctx=int(models.get("num_ctx") or config.num_ctx),
        keep_alive=str(models.get("keep_alive") or config.keep_alive),
        anthropic_request_timeout_s=int(
            models.get("anthropic_request_timeout_s") or config.anthropic_request_timeout_s
        ),
        plan_review=plan_review,
    )


def default_model_for(provider: str) -> str | None:
    """Model used when ``--role-provider`` changes the provider and ``--role-model`` is absent."""
    return {
        "ollama": DEFAULT_OLLAMA_MODEL,
        "openai": "gpt-4o-mini",
        "anthropic": DEFAULT_ANTHROPIC_MODEL,
        "claude-code": DEFAULT_ANTHROPIC_MODEL,
        "mock": "mock",
    }.get(provider.lower())


def set_all_roles(config: RoleConfig, provider: str | None, model: str | None) -> RoleConfig:
    """Point every role at one provider and/or model.

    A provider change without a model uses that provider's default model. A role
    already on that provider keeps its configured model from flowsmith.toml.
    """
    roles = dict(config.roles)
    for name, choice in roles.items():
        update: dict[str, str] = {}
        if provider and choice.provider != provider:
            update["provider"] = provider
            update["model"] = default_model_for(provider) or choice.model
        if model:
            update["model"] = model
        roles[name] = choice.model_copy(update=update)
    return config.model_copy(update={"roles": roles})


def apply_dev_model(config: RoleConfig, model: str | None) -> RoleConfig:
    """Override Dev's model. ``--dev-model`` wins over flowsmith.toml and ``--role-model``."""
    if not model:
        return config
    roles = dict(config.roles)
    roles["dev"] = roles["dev"].model_copy(update={"model": model.strip()})
    return config.model_copy(update={"roles": roles})


def apply_plan_review(config: RoleConfig, provider: str | None, model: str | None) -> RoleConfig:
    """Send the four LLM plan reviewers to one provider and model. The roles' other work is unchanged."""
    if not provider and not model:
        return config
    current = config.plan_review
    chosen = provider or (current.provider if current else None)
    if not chosen:
        raise ProviderError("--plan-review-model needs --plan-review-provider")
    picked = model or (current.model if current and current.provider == chosen else None) or default_model_for(chosen)
    if not picked:
        raise ProviderError(f"no default model for provider {chosen!r}; pass --plan-review-model")
    return config.model_copy(update={"plan_review": RoleChoice(provider=chosen, model=picked)})


def apply_role_overrides(
    config: RoleConfig,
    providers: list[str] | None,
    models: list[str] | None,
) -> RoleConfig:
    """Apply ``riya=ollama`` and ``dev=claude-sonnet-5-5`` overrides.

    A provider override without a model override uses that provider's default model.
    ``dev=ollama`` therefore calls ``qwen2.5-coder:14b``, not the previous model.
    """
    roles = dict(config.roles)
    explicit_models: set[str] = set()
    for item in models or []:
        role, _value = _split_override(item, "--role-model")
        explicit_models.add(role)
    for item in providers or []:
        role, value = _split_override(item, "--role-provider")
        update: dict[str, str] = {"provider": value}
        if role not in explicit_models:
            fallback = default_model_for(value)
            if fallback:
                update["model"] = fallback
        roles[role] = roles[role].model_copy(update=update)
    for item in models or []:
        role, value = _split_override(item, "--role-model")
        roles[role] = roles[role].model_copy(update={"model": value})
    return config.model_copy(update={"roles": roles})


def results_filename(config: RoleConfig) -> str:
    """Name a live results file from the provider and model of every role."""

    def safe(text: str) -> str:
        return "".join(char if char.isalnum() or char in "._-" else "-" for char in text)

    pairs = [(role, config.roles[role].provider, config.roles[role].model) for role in ROLES if role in config.roles]
    unique = {(provider, model) for _role, provider, model in pairs}
    review = config.plan_review
    suffix = f"_plan-review-{safe(review.provider)}-{safe(review.model)}" if review else ""
    if len(unique) == 1:
        provider, model = next(iter(unique))
        return f"eval-results-{safe(provider)}-{safe(model)}{suffix}.json"
    mix = "_".join(f"{role}-{safe(provider)}-{safe(model)}" for role, provider, model in pairs)
    return f"eval-results-{mix}{suffix}.json"


def _split_override(text: str, flag: str) -> tuple[str, str]:
    if "=" not in text:
        raise ProviderError(f"{flag} must look like riya=ollama, not {text!r}")
    role, value = text.split("=", 1)
    role = canonical_role(role.strip())
    value = value.strip()
    if role not in ROLES:
        raise ProviderError(f"unknown role {role!r}. Choose {', '.join(ROLES)}.")
    if not value:
        raise ProviderError(f"{flag} value for {role} is empty")
    return role, value


def uses_provider(config: RoleConfig, name: str) -> bool:
    choices = [*config.roles.values(), *([config.plan_review] if config.plan_review else [])]
    return any(choice.provider == name for choice in choices)


def build_role_providers(
    config: RoleConfig,
    project_root: Path,
    *,
    transport: object | None = None,
    max_output_tokens: int = LIVE_MAX_OUTPUT_TOKENS,
) -> dict[str, LLMProvider]:
    """Build one client per role. A key is read only when a role uses that provider."""
    cache: dict[tuple[str, str], LLMProvider] = {}
    built: dict[str, LLMProvider] = {}
    choices = dict(config.roles)
    if config.plan_review is not None:
        choices["plan_review"] = config.plan_review
    for role, choice in choices.items():
        key = (choice.provider, choice.model)
        if key not in cache:
            cache[key] = _build_one(
                choice.provider,
                choice.model,
                project_root,
                ollama_host=config.ollama_host,
                transport=transport,
                max_output_tokens=max_output_tokens,
                request_timeout_s=config.request_timeout_s,
                num_ctx=config.num_ctx,
                keep_alive=config.keep_alive,
                anthropic_request_timeout_s=config.anthropic_request_timeout_s,
            )
        built[role] = cache[key]
    return built


def _build_one(
    provider: str,
    model: str,
    project_root: Path,
    *,
    ollama_host: str,
    transport: object | None,
    max_output_tokens: int,
    request_timeout_s: int = 600,
    num_ctx: int = 16384,
    keep_alive: str = "30m",
    anthropic_request_timeout_s: int = 900,
) -> LLMProvider:
    selected = provider.lower()
    if selected == "ollama":
        return OllamaProvider(
            model=model,
            host=ollama_host,
            transport=transport,
            max_output_tokens=max_output_tokens,
            request_timeout_s=request_timeout_s,
            num_ctx=num_ctx,
            keep_alive=keep_alive,
        )
    if selected == "mock":
        return build_provider("mock", project_root)
    return build_provider(
        selected,
        project_root,
        model=model,
        ollama_host=ollama_host,
        max_output_tokens=max_output_tokens,
        request_timeout_s=anthropic_request_timeout_s if selected in ("anthropic", "claude-code") else None,
    )
