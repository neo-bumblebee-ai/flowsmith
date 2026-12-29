"""Group repeated `lessons.md` notes and draft skill-pack changes for a person to review.

Read-only: it never edits a skill pack. The draft says which notes repeat, across how many runs
and specs, and where a fix belongs. A person decides what, if anything, to change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

HEADING = re.compile(r"^## ([A-Za-z0-9_]+) iteration (\d+)\s*$")
GENERIC_LESSON = "- lesson: read the failing assertion before changing the next file."
PYTEST_ID = re.compile(r"^(?:FAILED|ERROR) (\S+?\.py)::(\S+)")
PYTEST_HINT = re.compile(r"tests/test_\w+\.py|\bassert\b|Error\b|\bpassed\b|\bfailed\b")
PYTEST_OTHER = "pytest output without a test id"
STALLED = "Your previous fix did not change the outcome"
RUFF = re.compile(r"^\S+\.py:\d+(?::\d+)? ([A-Z]+\d+) ")
SAMPLE_CHARS = 160


@dataclass(frozen=True)
class Note:
    run: str
    spec_id: str
    iteration: int
    detail: str


@dataclass
class Cluster:
    kind: str
    key: str
    notes: list[Note] = field(default_factory=list)

    @property
    def runs(self) -> list[str]:
        return sorted({note.run for note in self.notes})

    @property
    def specs(self) -> list[str]:
        return sorted({note.spec_id for note in self.notes})

    def stable(self, min_notes: int, min_runs: int) -> bool:
        return len(self.notes) >= min_notes and len(self.runs) >= min_runs


def parse_notes(text: str, run: str) -> list[Note]:
    """Split one `lessons.md` into notes. A note runs from its heading to the next note heading."""
    notes: list[Note] = []
    current: tuple[str, int] | None = None
    body: list[str] = []

    def close() -> None:
        if current is None:
            return
        lines = [line for line in body if line.strip() != GENERIC_LESSON]
        detail = "\n".join(lines).strip()
        if detail.startswith("- "):
            detail = detail[2:]
        if detail:
            notes.append(Note(run, current[0], current[1], detail))

    for line in text.splitlines():
        match = HEADING.match(line)
        if match:
            close()
            current = (match.group(1), int(match.group(2)))
            body = []
        elif current is not None:
            body.append(line)
    close()
    return notes


def _shape(line: str) -> str:
    """A line with names and numbers blanked, so the same failure on other names gets one key."""
    key = re.sub(r"`[^`]*`", "'…'", line)
    key = re.sub(r"\d+", "N", key)
    return key[:SAMPLE_CHARS]


def signatures(detail: str) -> list[tuple[str, str]]:
    """Each failure in a note, as a kind and a key that stays the same when the failure repeats.

    A note that lists several failing tests yields one signature per test. A retry that changed
    nothing yields ``stalled`` as well as the failure it repeated. Pytest output with no test id is
    one ``hidden-test`` group, so its text is never used as a key.
    """
    lines = [line.strip().removeprefix("- ") for line in detail.strip().splitlines() if line.strip()]
    found: list[tuple[str, str]] = []
    if lines and lines[0].startswith(STALLED):
        found.append(("stalled", "Previous fix did not change the outcome"))
        lines = lines[1:]
    for line in lines:
        if match := PYTEST_ID.match(line):
            test = re.sub(r"\[.*$", "", match.group(2))
            key = f"{match.group(1)}::{test}"
            if ("hidden-test", key) not in found:
                found.append(("hidden-test", key))
    if any(kind == "hidden-test" for kind, _ in found):
        return found
    first = lines[0] if lines else ""
    if first.startswith("Locked interface check failed"):
        found.append(("interface", "Locked interface check failed"))
    elif match := RUFF.match(first):
        found.append(("lint", f"ruff {match.group(1)}"))
    elif first == "notes:" and len(lines) > 1:
        found.append(("contract", _shape(lines[1])))
    elif PYTEST_HINT.search(detail):
        found.append(("hidden-test", PYTEST_OTHER))
    elif first:
        found.append(("other", _shape(first)))
    return found


def _run_name(folder: Path) -> str:
    """A folder named from the working directory, or by its last two parts, never as a machine path."""
    try:
        return folder.relative_to(Path.cwd().resolve()).as_posix() or "."
    except ValueError:
        return "…/" + "/".join(folder.parts[-2:])


def read_runs(paths: list[Path]) -> list[Note]:
    """Every note under the given files or folders. A file given twice is read once.

    A note's run is the folder of its file. A run that keeps one file per spec, such as
    ``runs/x/<spec>/lessons.md``, counts as the run ``runs/x``: a file whose notes are all for the
    spec its folder is named after is taken to be one of those.
    """
    files: dict[Path, None] = {}
    for path in paths:
        found = [path] if path.is_file() else sorted(path.rglob("lessons.md"))
        files.update(dict.fromkeys(file.resolve() for file in found))
    notes: list[Note] = []
    for file in files:
        parsed = parse_notes(file.read_text(encoding="utf-8"), "")
        one_spec = {note.spec_id for note in parsed} == {file.parent.name}
        home = file.parent.parent if one_spec else file.parent
        run = _run_name(home)
        notes.extend(Note(run, note.spec_id, note.iteration, note.detail) for note in parsed)
    return notes


def cluster(notes: list[Note]) -> list[Cluster]:
    """Group notes by signature, most notes first, then by kind and key, so the output is stable."""
    groups: dict[tuple[str, str], Cluster] = {}
    # A run folder reused by later evals keeps earlier notes; an identical note counts once.
    for note in dict.fromkeys(notes):
        for kind, key in signatures(note.detail):
            groups.setdefault((kind, key), Cluster(kind, key)).notes.append(note)
    return sorted(groups.values(), key=lambda c: (-len(c.notes), c.kind, c.key))


ADVICE = {
    "interface": (
        "`skills/dev/SKILL.md`",
        "Dev missed names the locked interface fixes. Consider a rule to check every locked name, "
        "argument and constant against the contract before replying.",
    ),
    "lint": (
        "`skills/dev/SKILL.md`",
        "Dev's code fails the ruff gate the same way. Consider a rule that names this check.",
    ),
    "stalled": (
        "`skills/dev/SKILL.md`",
        "Retries repeat a fix that did not work. Consider a rule to change approach after one failed fix.",
    ),
    "hidden-test": (
        "the spec, not a skill pack",
        "A hidden test fails the same way more than once. Find the spec sentence the test rests on and "
        "check it states the detail. Do not copy the test or its assertion into a skill pack: Dev must "
        "not be tuned to the hidden tests.",
    ),
    "contract": (
        "`skills/ava/SKILL.md`",
        "Ava's contract leaves out something the spec requires, the same way each time. Consider a rule "
        "that names what to carry over from the spec.",
    ),
    "other": (
        "to be decided",
        "Read the notes and decide whether a general rule would have prevented them.",
    ),
}


def _count(number: int, word: str) -> str:
    return f"{number} {word}" if number == 1 else f"{number} {word}s"


def _sample(detail: str) -> str:
    """The note's first line, trimmed, with backticks swapped so it fits in inline code."""
    lines = [line.strip().removeprefix("- ") for line in detail.strip().splitlines() if line.strip()]
    if len(lines) > 1 and lines[0] == "notes:":
        lines = lines[1:]
    text = lines[0].replace("`", "'") if lines else ""
    return text if len(text) <= SAMPLE_CHARS else text[: SAMPLE_CHARS - 1] + "…"


def proposal(clusters: list[Cluster], *, min_notes: int = 3, min_runs: int = 2) -> str:
    """A markdown draft for a person. Lists stable clusters with advice, then the rest in one line each.

    Hidden-test groups name the test and never quote the note, so no assertion text is passed on.
    """
    total = len({note for c in clusters for note in c.notes})
    runs = sorted({run for c in clusters for run in c.runs})
    stable = [c for c in clusters if c.stable(min_notes, min_runs)]
    rest = [c for c in clusters if not c.stable(min_notes, min_runs)]
    lines = [
        "# Proposed skill-pack changes (draft for review)",
        "",
        "Generated by `flowsmith lessons propose`. Nothing has been changed. A person reviews each item "
        "and makes any change by hand, in a reviewed pull request.",
        "",
        f"{_count(total, 'note')} from {_count(len(runs), 'run')} in {_count(len(clusters), 'group')}. "
        "A note that lists several failing tests "
        f"counts in each of their groups, and an identical note in one run counts once. Notes from "
        f"mock-provider runs are scripted, so leave those runs out. A group is stable when it has at "
        f"least {min_notes} notes from at least {min_runs} runs: {len(stable)} are.",
        "",
        "## Stable groups",
        "",
    ]
    if not stable:
        lines += ["None yet.", ""]
    for number, group in enumerate(stable, start=1):
        target, advice = ADVICE[group.kind]
        lines += [
            f"### {number}. {group.kind}: {group.key}",
            "",
            f"- Seen {_count(len(group.notes), 'time')} in {_count(len(group.runs), 'run')}, "
            f"specs: {', '.join(group.specs)}.",
            f"- Where a fix belongs: {target}.",
            f"- Suggestion: {advice}",
        ]
        first = group.notes[0]
        if group.kind != "hidden-test":
            lines.append(
                f"- Example note ({first.run}, {first.spec_id} iteration {first.iteration}): `{_sample(first.detail)}`"
            )
        lines.append("")
    lines += ["## Not stable yet", ""]
    if not rest:
        lines += ["None.", ""]
    for group in rest:
        lines.append(
            f"- {group.kind}: {group.key} ({_count(len(group.notes), 'note')}, {_count(len(group.runs), 'run')})"
        )
    return "\n".join(lines).rstrip() + "\n"
