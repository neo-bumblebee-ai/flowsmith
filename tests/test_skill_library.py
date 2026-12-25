"""Which playbook is loaded for a spec or a failure."""

from __future__ import annotations

from flowsmith.policy import find_repo_root
from flowsmith.skill_library import render_skills, select_library

ROOT = find_repo_root() / "skills" / "library"


def test_spec_name_loads_the_scd2_playbook() -> None:
    chosen = select_library(ROOT, spec_id="facts_and_late_arrivals", spec_text="Load premium facts.", failure="")
    names = [item.name for item in chosen]
    assert "scd2_lookup" in names
    assert "duckdb" in names
    assert "streaming_fakebroker" not in names


def test_binder_exception_loads_duckdb_and_staging_varchar() -> None:
    chosen = select_library(
        ROOT,
        spec_id="credit_and_snapshots",
        spec_text="Build snapshot facts.",
        failure='BinderException: VARCHAR vs INTEGER in "written_amount < ?"',
    )
    names = [item.name for item in chosen]
    assert "duckdb" in names
    assert "staging_varchar" in names
    text = render_skills(chosen)
    assert "TRY_CAST" in text
    assert "Don't do this" in text


def test_streaming_failure_loads_the_publish_demo_playbook() -> None:
    chosen = select_library(
        ROOT,
        spec_id="streaming_serving",
        spec_text="",
        failure="assert publish_demo(FakeBroker()) == 7",
    )
    names = [item.name for item in chosen]
    assert "streaming_fakebroker" in names
    assert any("return 7" in item.body or "return len(events)" in item.body for item in chosen)
