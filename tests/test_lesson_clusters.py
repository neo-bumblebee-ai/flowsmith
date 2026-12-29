"""`flowsmith lessons propose`: group repeated notes into a draft and change nothing."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from flowsmith.cli import app
from flowsmith.lesson_clusters import Note, cluster, parse_notes, proposal, read_runs, signatures
from flowsmith.lessons import Lessons

ROOT = Path(__file__).resolve().parents[1]
SEED = "# Lessons learned\n\nSeed text.\n"
INTERFACE = "Locked interface check failed. You must define exactly these names.\n## Locked interface\n- `f(x)`"
TWO_TESTS = (
    "FAILED tests/test_facts.py::test_zero_is_loaded - AssertionError: secret detail\n"
    "FAILED tests/test_facts.py::test_reload_is_idempotent - assert 2 == 1"
)


def write_run(root: Path, name: str, notes: list[tuple[str, int, str]], per_spec: bool = False) -> None:
    for spec_id, iteration, detail in notes:
        folder = root / name / spec_id if per_spec else root / name
        Lessons(folder / "lessons.md", SEED).append_failure(spec_id, iteration, detail)


def test_parse_keeps_nested_headings_in_the_note_and_drops_the_generic_lesson(tmp_path: Path) -> None:
    lessons = Lessons(tmp_path / "lessons.md", SEED)
    lessons.append_failure("facts", 1, INTERFACE)
    lessons.append_failure("facts", 2, "warehouse/facts.py:12 F841 Local variable `op` is never used")
    notes = parse_notes((tmp_path / "lessons.md").read_text(encoding="utf-8"), "run")
    assert [(n.spec_id, n.iteration) for n in notes] == [("facts", 1), ("facts", 2)]
    assert "## Locked interface" in notes[0].detail
    assert "lesson: read the failing assertion" not in notes[0].detail
    assert signatures(notes[1].detail) == [("lint", "ruff F841")]


def test_signatures() -> None:
    assert signatures(INTERFACE) == [("interface", "Locked interface check failed")]
    assert signatures(TWO_TESTS) == [
        ("hidden-test", "tests/test_facts.py::test_zero_is_loaded"),
        ("hidden-test", "tests/test_facts.py::test_reload_is_idempotent"),
    ]
    assert signatures("Your previous fix did not change the outcome. Try a different approach.")[0][0] == "stalled"
    assert signatures("Spec 12 needs `col_a` on line 4") == signatures("Spec 7 needs `col_b` on line 90")


def test_stable_groups_need_enough_notes_and_runs(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    write_run(runs, "a", [("facts", 1, INTERFACE), ("facts", 2, INTERFACE)])
    write_run(runs, "b", [("dims", 1, INTERFACE)], per_spec=True)
    write_run(runs, "c", [("facts", 1, "warehouse/facts.py:3 F401 unused import")] * 1)
    write_run(runs, "c2", [("facts", 1, "warehouse/facts.py:9 F401 unused import")])
    write_run(runs, "c2", [("facts", 2, "warehouse/facts.py:9 F401 unused import")])
    groups = cluster(read_runs([runs]))
    by_key = {group.key: group for group in groups}
    interface = by_key["Locked interface check failed"]
    assert len(interface.notes) == 3
    assert interface.runs == ["…/runs/a", "…/runs/b"]
    assert interface.specs == ["dims", "facts"]
    assert interface.stable(3, 2)
    assert by_key["ruff F401"].stable(3, 2)
    assert not by_key["ruff F401"].stable(4, 2)

    text = proposal(groups, min_notes=3, min_runs=2)
    assert "### 1. interface: Locked interface check failed" in text
    assert "`skills/dev/SKILL.md`" in text
    assert "6 notes from 4 runs in 2 groups" in text
    assert str(tmp_path) not in text


def test_an_identical_note_in_a_reused_run_folder_counts_once(tmp_path: Path) -> None:
    write_run(tmp_path, "eval", [("facts", 1, INTERFACE), ("facts", 1, INTERFACE)])
    groups = cluster(read_runs([tmp_path / "eval"]))
    assert len(groups) == 1 and len(groups[0].notes) == 1


def test_hidden_test_groups_point_at_the_spec_and_never_quote_the_note(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    for name in ("a", "b", "c"):
        write_run(runs, name, [("facts", 1, TWO_TESTS)], per_spec=True)
    text = proposal(cluster(read_runs([runs])))
    assert "hidden-test: tests/test_facts.py::test_zero_is_loaded" in text
    assert "hidden-test: tests/test_facts.py::test_reload_is_idempotent" in text
    assert "the spec, not a skill pack" in text
    assert "secret detail" not in text and "assert 2 == 1" not in text
    assert "3 notes from 3 runs in 2 groups" in text


def test_no_notes_gives_an_empty_draft(tmp_path: Path) -> None:
    Lessons(tmp_path / "lessons.md", SEED)
    text = proposal(cluster(read_runs([tmp_path / "lessons.md"])))
    assert "0 notes from 0 runs in 0 groups" in text
    assert "None yet." in text


def test_cli_writes_the_draft_and_leaves_skill_packs_alone(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    write_run(runs, "a", [("facts", 1, INTERFACE)])
    write_run(runs, "b", [("facts", 1, INTERFACE), ("facts", 2, INTERFACE)])
    skills = sorted(p.read_bytes() for p in (ROOT / "skills").rglob("*") if p.is_file())
    out = tmp_path / "proposal.md"
    result = CliRunner().invoke(app, ["lessons", "propose", str(runs), "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert "### 1. interface" in out.read_text(encoding="utf-8")
    assert sorted(p.read_bytes() for p in (ROOT / "skills").rglob("*") if p.is_file()) == skills

    printed = CliRunner().invoke(app, ["lessons", "propose", str(runs), "--min-runs", "3"])
    assert printed.exit_code == 0 and "None yet." in printed.output

    missing = CliRunner().invoke(app, ["lessons", "propose", str(tmp_path / "nope")])
    assert missing.exit_code == 2


def test_error_lines_classes_and_bare_pytest_output_never_become_keys() -> None:
    assert signatures("ERROR tests/test_facts.py::TestLoad::test_x[a] - AssertionError: expected 3 rows") == [
        ("hidden-test", "tests/test_facts.py::TestLoad::test_x")
    ]
    bare = signatures("E   assert 3 == 4\n1 failed in 0.2s")
    assert bare == [("hidden-test", "pytest output without a test id")]
    text = proposal(cluster([Note("r1", "facts", 1, "E   assert 3 == 4"), Note("r2", "facts", 1, "E   assert 3 == 4")]))
    assert "3 == 4" not in text


def test_a_stalled_retry_keeps_the_failure_it_repeated() -> None:
    detail = (
        "Your previous fix did not change the outcome. Try a different approach.\nFAILED tests/test_a.py::test_b - x"
    )
    assert signatures(detail) == [
        ("stalled", "Previous fix did not change the outcome"),
        ("hidden-test", "tests/test_a.py::test_b"),
    ]
    ruff = "Your previous fix did not change the outcome. Try a different approach.\nwarehouse/a.py:3 F841 unused"
    assert signatures(ruff) == [("stalled", "Previous fix did not change the outcome"), ("lint", "ruff F841")]


def test_contract_notes_group_by_their_gap() -> None:
    first = "notes:\n- contract drops `load_claims` from warehouse/facts.py\nrequested_changes:\n- add it"
    second = "notes:\n- contract drops `park_late` from warehouse/facts.py\nrequested_changes:\n- add it"
    assert signatures(first) == signatures(second)
    assert signatures(first)[0][0] == "contract"
    text = proposal(cluster([Note(r, "facts", 1, d) for r, d in (("a", first), ("b", second), ("c", first))]))
    assert "`skills/ava/SKILL.md`" in text and "contract drops 'load_claims'" in text


def test_runs_keep_their_names_for_file_and_overlapping_arguments(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    write_run(tmp_path / "runs", "x", [("facts", 1, INTERFACE)], per_spec=True)
    write_run(tmp_path / "runs", "y", [("facts", 1, INTERFACE)], per_spec=True)
    files = [Path("runs/x/facts/lessons.md"), Path("runs/y/facts/lessons.md")]
    assert sorted(note.run for note in read_runs(files)) == ["runs/x", "runs/y"]
    both = read_runs([Path("runs"), Path("runs/x"), files[0]])
    assert sorted(note.run for note in both) == ["runs/x", "runs/y"]


def test_out_may_not_write_into_skill_packs() -> None:
    result = CliRunner().invoke(
        app,
        ["lessons", "propose", str(ROOT / "skills" / "lessons.md"), "--out", str(ROOT / "skills" / "dev" / "SKILL.md")],
    )
    assert result.exit_code == 2
