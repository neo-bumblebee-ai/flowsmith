"""Make the warehouse package importable when pytest is launched from the repo root."""

from __future__ import annotations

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
