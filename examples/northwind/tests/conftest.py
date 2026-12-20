"""Make the warehouse package importable when pytest is launched from the repo root."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture
def northwind_root() -> Path:
    return ROOT


@pytest.fixture
def data_dir(northwind_root: Path) -> Path:
    return northwind_root / "data"


@pytest.fixture
def rules_path(northwind_root: Path) -> Path:
    return northwind_root / "dq" / "rules.yaml"


@pytest.fixture
def extended_data(tmp_path: Path, data_dir: Path):
    """Copy the sample extracts and append extra rows, so a test can use cases the samples lack."""

    def build(extra: dict[str, list[str]]) -> Path:
        target = tmp_path / "data"
        if not target.exists():
            shutil.copytree(data_dir, target)
        for name, lines in extra.items():
            path = target / name
            text = path.read_text(encoding="utf-8")
            if not text.endswith("\n"):
                text += "\n"
            path.write_text(text + "\n".join(lines) + "\n", encoding="utf-8")
        return target

    return build
