"""Remember live passes so a rerun does not pay for a spec that already passed.

The key covers the spec, its reference tests, the harness source, and the
provider/model of every role. Any change to those is a cache miss.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from flowsmith.catalog import SCENARIOS
from flowsmith.models import SpecDoc, SpecReport

CACHE_FILE = Path(".flowsmith-cache") / "live-passes.json"
_HARNESS_SUFFIXES = {".py", ".md", ".yaml", ".yml"}


def cache_path(project_root: Path) -> Path:
    """``FLOWSMITH_CACHE_DIR`` overrides the default ``.flowsmith-cache`` under the repo."""
    override = os.environ.get("FLOWSMITH_CACHE_DIR")
    if override:
        return Path(override) / CACHE_FILE.name
    return project_root / CACHE_FILE


def _digest_files(paths: list[Path], root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths):
        if not path.is_file():
            continue
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def harness_hash(project_root: Path) -> str:
    """Hash of the harness code, role skills, and guardrails. Prices are excluded."""
    paths = [
        path
        for base in (project_root / "src" / "flowsmith", project_root / "skills")
        if base.is_dir()
        for path in base.rglob("*")
        if path.suffix in _HARNESS_SUFFIXES and "__pycache__" not in path.parts
    ]
    paths.append(project_root / "guardrails.yaml")
    return _digest_files(paths, project_root)


def spec_hash(spec: SpecDoc, project_root: Path) -> str:
    """Hash of the spec file and the reference tests it is graded against."""
    reference = project_root / "examples" / "northwind"
    tests = [reference / relative for relative in SCENARIOS[spec.id].tests]
    tests.append(reference / "tests" / "conftest.py")
    spec_path = Path(spec.path)
    digest = hashlib.sha256(spec_path.read_bytes() if spec_path.is_file() else spec.body.encode("utf-8"))
    digest.update(_digest_files(tests, project_root).encode("utf-8"))
    return digest.hexdigest()


def cache_key(spec: SpecDoc, project_root: Path, role_models: dict[str, str], harness: str | None = None) -> str:
    payload = {
        "spec": spec.id,
        "spec_hash": spec_hash(spec, project_root),
        "harness_hash": harness or harness_hash(project_root),
        "models": dict(sorted(role_models.items())),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


class PassCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._entries: dict[str, dict[str, object]] = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                loaded = {}
            if isinstance(loaded, dict):
                self._entries = {str(key): value for key, value in loaded.items() if isinstance(value, dict)}

    def get(self, key: str) -> dict[str, object] | None:
        return self._entries.get(key)

    def put(self, key: str, report: SpecReport) -> None:
        self._entries[key] = {
            "id": report.id,
            "title": report.title,
            "provider": report.provider,
            "model": report.model,
            "role_models": report.role_models,
            "cost_usd": report.cost_usd,
            "trace_path": report.trace_path,
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.tmp")
        temporary.write_text(json.dumps(self._entries, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        temporary.replace(self.path)


def cached_report(entry: dict[str, object]) -> SpecReport:
    """A pass replayed from the cache. It costs nothing in this run."""
    role_models = entry.get("role_models")
    return SpecReport(
        id=str(entry["id"]),
        title=str(entry.get("title") or entry["id"]),
        passed=True,
        iterations=0,
        steps=0,
        cost_usd=0.0,
        tokens=0,
        stop_reason="cached_pass",
        tests_passed=True,
        review_approved=True,
        trace_path=str(entry.get("trace_path") or ""),
        pr_status="cached",
        mode="cached",
        provider=str(entry.get("provider") or ""),
        model=str(entry.get("model") or ""),
        role_models=role_models if isinstance(role_models, dict) else {},
    )


def role_model_labels(providers: dict[str, object]) -> dict[str, str]:
    return {role: f"{getattr(item, 'name', '')}/{getattr(item, 'model', '')}" for role, item in providers.items()}
