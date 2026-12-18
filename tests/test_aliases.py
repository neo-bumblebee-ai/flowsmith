"""Old role identifiers still resolve and log one deprecation line."""

from __future__ import annotations

from flowsmith.aliases import _WARNED, ROLE_ALIASES, ROUTE_ALIASES, SKILL_ALIASES
from flowsmith.dev_skill import dev_playbook_enabled
from flowsmith.models import TessVerdict
from flowsmith.role_config import apply_role_overrides, load_role_config


def test_previous_role_flag_maps_to_the_current_id(tmp_path, capsys) -> None:
    _WARNED.clear()
    old, new = next(item for item in ROLE_ALIASES.items() if item[1] == "dev")
    config = apply_role_overrides(load_role_config(None), [f"{old}=ollama"], [])
    assert config.roles[new].provider == "ollama"
    assert config.roles[new].model.startswith("qwen2.5-coder")
    assert f"deprecated role name {old}; use {new}" in capsys.readouterr().err

    path = tmp_path / "flowsmith.toml"
    path.write_text(f'[roles.{old}]\nprovider = "ollama"\nmodel = "custom"\n', encoding="utf-8")
    loaded = load_role_config(path)
    assert loaded.roles[new].model == "custom"


def test_previous_route_and_playbook_ids_still_work(capsys) -> None:
    _WARNED.clear()
    old_route = next(key for key, value in ROUTE_ALIASES.items() if value == "dev" and key in ROLE_ALIASES)
    verdict = TessVerdict.model_validate({"approved": False, "route": old_route})
    assert verdict.route == "dev"
    old_skill = next(iter(SKILL_ALIASES))
    assert dev_playbook_enabled("anthropic", old_skill)
    assert "deprecated role name" in capsys.readouterr().err
