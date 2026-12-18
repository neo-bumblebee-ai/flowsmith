"""Apply Dev's search/replace edits to the files it already wrote.

A retry sends edits instead of whole files, which cuts output tokens. Edits are
all-or-nothing: if one does not apply, none are kept and Dev is asked once for
full files.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from flowsmith.models import ChangeSet, FileEdit, FileWrite

EDIT_INSTRUCTIONS = (
    "Reply with search/replace edits against the current files above, not full rewrites. "
    'JSON shape: {"summary": str, "edits": [{"path": str, "search": str, "replace": str}]}. '
    "Copy each search string exactly from the current file, including indentation, "
    "and make it long enough to match exactly once. Edits to one file apply in order. "
    'To rewrite a whole file instead, put it in "files": [{"path": str, "content": str}].'
)


def apply_edits(
    workspace: Path,
    edits: list[FileEdit],
    resolve: Callable[[str], str | None],
) -> tuple[list[FileWrite], list[str]]:
    """Return the edited files, or no files and the reasons the edits failed.

    ``resolve`` maps Dev's path to a writable workspace path, or None to deny it.
    """
    contents: dict[str, str] = {}
    order: list[str] = []
    problems: list[str] = []
    for number, edit in enumerate(edits, start=1):
        target = resolve(edit.path)
        label = f"edit {number} ({edit.path})"
        if target is None:
            problems.append(f"{label}: path is not writable")
            continue
        if target not in contents:
            path = workspace / target
            if not path.is_file():
                problems.append(f"{label}: {target} does not exist yet; send it in files")
                continue
            contents[target] = path.read_text(encoding="utf-8")
            order.append(target)
        if not edit.search:
            problems.append(f"{label}: search is empty")
            continue
        count = contents[target].count(edit.search)
        if count != 1:
            where = "not found" if count == 0 else f"matches {count} times"
            problems.append(f"{label}: search text {where} in {target}")
            continue
        contents[target] = contents[target].replace(edit.search, edit.replace, 1)
    if problems:
        return [], problems
    return [FileWrite(path=path, content=contents[path]) for path in order], []


def drop_cut_files(change: ChangeSet, finish_reason: str) -> tuple[ChangeSet, list[str]]:
    """Refuse files that a cut-off reply left broken, instead of writing them.

    The JSON parser can close a reply that stopped at the output limit, so a
    truncated file would otherwise land on disk and fail import as a SyntaxError.
    When the reply hit the limit, the last file is dropped even if it compiles,
    because it may end early at a clean line.
    """
    truncated = finish_reason in {"length", "max_tokens"}
    limit_note = " The reply hit the output limit and was cut off." if truncated else ""
    kept: list[FileWrite] = []
    notes: list[str] = []
    last = len(change.files) - 1
    for index, item in enumerate(change.files):
        if truncated and index == last:
            notes.append(
                f"write denied: {item.path} was cut off at the output limit. "
                "Send it again; for a retry, send search/replace edits instead of whole files."
            )
            continue
        if item.path.endswith(".py"):
            try:
                compile(item.content, item.path, "exec")
            except SyntaxError as exc:
                notes.append(f"write denied: {item.path} line {exc.lineno}: SyntaxError: {exc.msg}.{limit_note}")
                continue
        kept.append(item)
    return ChangeSet(summary=change.summary, files=kept, edits=change.edits), notes
