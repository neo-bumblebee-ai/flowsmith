"""Shared plumbing for the random-feed tests.

Each random-feed test builds its feeds from a fixed seed, runs the module under test, and
compares a short hash of every result with the hash the reference module gives. The hashes are
in ``fuzz_expected.json``, written by ``scripts/build_fuzz_expected.py``. A hash says whether a
result is right without saying what the right result is.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

EXPECTED = Path(__file__).resolve().parent / "fuzz_expected.json"


def canon(value):
    """Turn a result into plain JSON values. Numbers keep four decimals, whatever type stored them."""
    if isinstance(value, bool) or value is None or isinstance(value, int | str):
        return value
    if isinstance(value, Decimal | float):
        return f"{Decimal(str(value)):.4f}"
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): canon(item) for key, item in sorted(value.items())}
    if isinstance(value, list | tuple):
        return [canon(item) for item in value]
    return repr(value)


def digest(value) -> str:
    text = json.dumps(canon(value), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def attempt(call):
    """Run one step. An exception becomes part of the result, so one bad feed does not hide the rest."""
    try:
        return call()
    except Exception as exc:  # noqa: BLE001
        return f"raised {type(exc).__name__}: {str(exc)[:200]}"


def expected_for(spec_id: str) -> dict:
    return json.loads(EXPECTED.read_text(encoding="utf-8"))[spec_id]


def check(spec_id: str, part: str, cases: list, results: list[dict]) -> None:
    """Fail with the smallest wrong feed and what the module returned for it."""
    expected = expected_for(spec_id)
    assert digest(cases) == expected["inputs"], "the feed generator changed; rebuild fuzz_expected.json"
    wrong = [index for index, result in enumerate(results) if digest(result[part]) != expected[part][index]]
    if not wrong:
        return
    smallest = min(wrong, key=lambda index: len(repr(cases[index])))
    message = (
        f"{len(wrong)} of {len(cases)} random feeds give a wrong {part}. "
        f"Smallest wrong feed: {cases[smallest]!r} Result: {canon(results[smallest][part])!r}"
    )
    raise AssertionError(message[:3000])
