"""Parse JSON objects from model output. Model text is data, never a command."""

from __future__ import annotations

import json
import re
from typing import Any, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)
_FENCE = re.compile(r"```([^\n`]*)\n(.*?)```", re.DOTALL)
_KEYISH = re.compile(
    r"(?i)(api[_-]?key|secret|token|authorization|bearer)\s*[:=]\s*\S+"
    r"|sk-[A-Za-z0-9]{8,}|ghp_[A-Za-z0-9]{8,}"
)


class ModelOutputError(ValueError):
    """A Dev reply that did not yield files. The preview is scrubbed."""

    def __init__(
        self,
        message: str,
        *,
        preview: str,
        finish_reason: str,
        input_tokens: int,
        output_tokens: int,
        cached: int,
        seconds: float,
        cost_usd: float = 0.0,
    ) -> None:
        super().__init__(message)
        self.preview = preview
        self.finish_reason = finish_reason
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cached = cached
        self.seconds = seconds
        self.cost_usd = cost_usd


def scrub_preview(text: str, limit: int = 300) -> str:
    """Short log text with key-like assignments removed."""
    cleaned = _KEYISH.sub("[redacted]", text.replace("\r", " ").replace("\n", " "))
    return cleaned[:limit]


def parse_model(text: str, model: type[T]) -> T:
    if model.__name__ == "ChangeSet":
        return model.model_validate(parse_dev_changeset(text))
    found = _best_json_object(text)
    if not isinstance(found, dict):
        raise ValueError("model output did not contain a JSON object")
    return model.model_validate(found)


def parse_dev_changeset(text: str) -> dict[str, Any]:
    """Pull a change set out of fenced JSON, prose, or python fences."""
    found = _best_json_object(text)
    if isinstance(found, dict):
        files = _files_from_payload(found)
        edits = _edits_from_payload(found)
        if files or edits or any(key in found for key in ("files", "changes", "file", "code_files", "edits")):
            summary = found.get("summary") or ""
            return {"summary": "" if summary is None else str(summary), "files": files, "edits": edits}
        if found.get("path") and (found.get("content") or found.get("code") or found.get("body")):
            return {"summary": "", "files": [_file_dict(found)]}
    blocks = _code_blocks(text)
    if blocks:
        return {"summary": "", "files": blocks}
    raise ValueError("model output did not contain a JSON object")


def _files_from_payload(payload: dict[str, Any]) -> list[dict[str, str]]:
    raw = payload.get("files")
    if not raw:
        raw = payload.get("changes") or payload.get("file") or payload.get("code_files") or []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    files: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, dict):
            files.append(_file_dict(item))
    return [item for item in files if item["path"] and item["content"].strip()]


def _edits_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Search/replace blocks. Values stay exactly as sent; whitespace matters."""
    raw = payload.get("edits") or payload.get("patches") or payload.get("replacements") or []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict) and (item.get("path") or item.get("file"))]


def _file_dict(raw: dict[str, Any]) -> dict[str, str]:
    path = raw.get("path") or raw.get("filename") or raw.get("file") or ""
    content = raw.get("content")
    if content is None:
        content = raw.get("code")
    if content is None:
        content = raw.get("body") if raw.get("body") is not None else raw.get("text") or ""
    text = content if isinstance(content, str) else str(content)
    if text and not text.endswith("\n"):
        text += "\n"
    return {"path": str(path).strip(), "content": text}


def _best_json_object(text: str) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for piece in _candidate_fragments(text):
        loaded = _loads_loose(piece)
        if isinstance(loaded, dict):
            candidates.append(loaded)
        elif isinstance(loaded, list):
            candidates.extend(item for item in loaded if isinstance(item, dict))
    if not candidates:
        return None
    with_files = [item for item in candidates if _files_from_payload(item) or _edits_from_payload(item)]
    return with_files[-1] if with_files else candidates[-1]


def _candidate_fragments(text: str) -> list[str]:
    pieces: list[str] = []
    for match in _FENCE.finditer(text):
        header = match.group(1).strip().lower()
        body = match.group(2).strip()
        if header in {"", "json"} or body.startswith("{"):
            pieces.append(body)
    raw = text.strip()
    pieces.extend(_balanced_objects(raw))
    if not pieces and "{" in raw:
        start = raw.find("{")
        end = raw.rfind("}")
        if end > start:
            pieces.append(raw[start : end + 1])
    return pieces


def _balanced_objects(text: str) -> list[str]:
    found: list[str] = []
    start = -1
    depth = 0
    in_string = False
    escape = False
    for index, char in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}" and depth:
            depth -= 1
            if depth == 0 and start >= 0:
                found.append(text[start : index + 1])
                start = -1
    if start >= 0:
        found.append(text[start:])
    return found


def _loads_loose(fragment: str) -> Any:
    cleaned = _strip_trailing_commas(fragment.strip())
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        closed = _strip_trailing_commas(_close_brackets(cleaned))
        try:
            return json.loads(closed)
        except json.JSONDecodeError:
            return None


def _strip_trailing_commas(text: str) -> str:
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r",(\s*[}\]])", r"\1", text)
    return text


def _close_brackets(text: str) -> str:
    stack: list[str] = []
    in_string = False
    escape = False
    for char in text:
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            stack.append("}")
        elif char == "[":
            stack.append("]")
        elif char in "}]" and stack and stack[-1] == char:
            stack.pop()
    if in_string:
        text += '"'
    text = _strip_trailing_commas(text)
    return text + "".join(reversed(stack))


def _code_blocks(text: str) -> list[dict[str, str]]:
    files: list[dict[str, str]] = []
    for match in _FENCE.finditer(text):
        header = match.group(1).strip()
        if header.lower() == "json":
            continue
        body = match.group(2)
        if not body.strip():
            continue
        path = _path_from_header(header) or _path_before(text, match.start())
        if not path:
            continue
        content = body if body.endswith("\n") else body + "\n"
        files.append({"path": path, "content": content})
    return files


def _path_from_header(header: str) -> str:
    for part in header.replace("`", " ").split():
        if "/" in part or part.endswith((".py", ".yaml", ".yml")):
            return part
    return ""


def _path_before(text: str, index: int) -> str:
    window = text[max(0, index - 200) : index]
    match = re.search(r"((?:warehouse|dq|sql)/[A-Za-z0-9_./-]+\.(?:py|yaml|yml))\s*$", window)
    return match.group(1) if match else ""
