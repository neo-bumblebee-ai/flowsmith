"""Record what the reference modules return for the random feeds of the hard tier.

The three ``test_*_fuzz.py`` hidden tests build random feeds from a fixed seed. This script
runs the reference modules on those feeds and writes a short hash of every result to
``examples/northwind/tests/fuzz_expected.json``. Run it after changing a reference module or a
feed generator. No model is called.

    uv run python scripts/build_fuzz_expected.py
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NORTHWIND = ROOT / "examples" / "northwind"
TESTS = ("test_earning_fuzz", "test_scd2_backdated_fuzz", "test_triangle_fuzz")


def main() -> int:
    sys.path[:0] = [str(NORTHWIND), str(NORTHWIND / "tests")]
    support = importlib.import_module("fuzz_support")
    expected: dict[str, dict] = {}
    for name in TESTS:
        module = importlib.import_module(name)
        cases, results = module._cases(), module._results()
        broken = [index for index, result in enumerate(results) if "raised " in json.dumps(support.canon(result))]
        if broken:
            raise SystemExit(f"{name}: the reference raised on feeds {broken[:5]}")
        entry = {"inputs": support.digest(cases)}
        for part in module.PARTS:
            entry[part] = [support.digest(result[part]) for result in results]
        expected[module.SPEC] = entry
        print(f"{module.SPEC}: {len(cases)} feeds, {len(module.PARTS)} parts")
    support.EXPECTED.write_text(json.dumps(expected, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {support.EXPECTED.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
