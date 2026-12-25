"""Reading a file list out of messy model output."""

from __future__ import annotations

import json

from flowsmith.parsing import parse_dev_changeset, scrub_preview
from flowsmith.providers import _read_chat_stream


def test_fenced_json_and_prose_and_trailing_comma() -> None:
    text = """Here is the patch:
```json
{"summary": "ok", "files": [{"path": "warehouse/quality.py", "content": "x = 1",}],}
```
Thanks.
"""
    parsed = parse_dev_changeset(text)
    assert parsed["files"][0]["path"] == "warehouse/quality.py"
    assert parsed["files"][0]["content"].startswith("x = 1")


def test_changes_key_and_truncated_object() -> None:
    text = 'prefix {"summary": "partial", "changes": [{"filename": "warehouse/streaming.py", "code": "return 7\\n"'
    parsed = parse_dev_changeset(text)
    assert parsed["files"][0]["path"] == "warehouse/streaming.py"
    assert "return 7" in parsed["files"][0]["content"]


def test_python_fence_when_json_is_missing() -> None:
    text = "I wrote the module.\n```python warehouse/quality.py\ndef load_rules(path):\n    return {}\n```\n"
    parsed = parse_dev_changeset(text)
    assert parsed["files"] == [{"path": "warehouse/quality.py", "content": "def load_rules(path):\n    return {}\n"}]


def test_empty_output_raises() -> None:
    try:
        parse_dev_changeset("   ")
    except ValueError as exc:
        assert "JSON" in str(exc)
    else:
        raise AssertionError("empty output should fail")


def test_scrub_preview_drops_key_assignments() -> None:
    text = 'token = "ghp_abcdefghijklmnopqrstuvwxyz" and more'
    assert "ghp_" not in scrub_preview(text)
    assert "[redacted]" in scrub_preview(text)


def test_stream_reassembles_a_split_reasoning_event() -> None:
    payload = {
        "choices": [{"delta": {"content": '{"summary": "ok", "files": []}'}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 8}},
    }
    raw = ("data: " + json.dumps(payload) + "\n\n").encode()
    chunks = [raw[:20], raw[20:40], raw[40:]]

    class Response:
        def __iter__(self):
            yield from chunks

    body = _read_chat_stream(Response())
    assert "files" in body["choices"][0]["message"]["content"]
    assert body["finish_reason"] == "stop"
    assert body["usage"]["prompt_tokens"] == 10


def test_stream_uses_reasoning_content_when_content_is_empty() -> None:
    first = {"choices": [{"delta": {"reasoning_content": '{"files": [{"path": "warehouse/quality.py", '}}]}
    second = {
        "choices": [{"delta": {"reasoning_content": '"content": "pass\\n"}]}\n'}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2},
    }
    lines = ("data: " + json.dumps(first) + "\n" + "data: " + json.dumps(second) + "\n").encode()

    class Response:
        def __iter__(self):
            yield lines

    body = _read_chat_stream(Response())
    assert "warehouse/quality.py" in body["choices"][0]["message"]["content"]


def test_stream_keeps_reasoning_when_content_json_has_no_files() -> None:
    visible = {"choices": [{"delta": {"content": '{"summary": "ok", "files": []}'}}]}
    hidden = {
        "choices": [
            {
                "delta": {
                    "reasoning_content": ('{"files": [{"path": "warehouse/streaming.py", "content": "return 7\\n"}]}')
                },
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 9, "completion_tokens": 40},
    }
    raw = ("data: " + json.dumps(visible) + "\ndata: " + json.dumps(hidden) + "\n").encode()

    class Response:
        def __iter__(self):
            yield raw[:30]
            yield raw[30:]

    body = _read_chat_stream(Response())
    parsed = parse_dev_changeset(body["choices"][0]["message"]["content"])
    assert parsed["files"][0]["path"] == "warehouse/streaming.py"
    assert "return 7" in parsed["files"][0]["content"]
