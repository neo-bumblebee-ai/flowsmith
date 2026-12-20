"""Mutation check: do the hidden tests notice when the reference warehouse is wrong?

A pass on a hidden test only means something if the test would fail on broken code. This script
plants one small bug at a time in the reference modules (a flipped comparison, ``AND`` for ``OR``,
an inner join for a left join, and so on), runs the hidden tests, and records whether any test
failed. A mutant no test catches is a survivor: either the change does not alter behaviour, or
the tests have a gap. No model is called.

    uv run python scripts/mutation_check.py                 write docs/mutation.json
    uv run python scripts/mutation_check.py --only cdc.py   one module, print survivors
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NORTHWIND = ROOT / "examples" / "northwind"
OUT = ROOT / "docs" / "mutation.json"
TIMEOUT_S = 120
# These two only run in the optional Docker demo (Postgres, Redpanda). No hidden test imports them.
DOCKER_ONLY = {"kafka_io.py": "Docker demo only", "serving_postgres.py": "Docker demo only"}

# Each pair is (find, replace) inside a SQL string. Spaces keep the match on whole tokens.
SQL_SWAPS = [
    (" <= ", " < "),
    (" >= ", " > "),
    (" < ", " <= "),
    (" > ", " >= "),
    (" = ", " <> "),
    (" <> ", " = "),
    (" AND ", " OR "),
    (" OR ", " AND "),
    ("LEFT JOIN", "JOIN"),
    ("SUM(", "MAX("),
    ("MAX(", "MIN("),
    ("MIN(", "MAX("),
    (" DESC", " ASC"),
    ("IS NOT NULL", "IS NULL"),
    ("NOT EXISTS", "EXISTS"),
    ("NOT IN", "IN"),
    ("DISTINCT ", ""),
]
SQL_WORDS = ("SELECT ", "INSERT ", "UPDATE ", "DELETE ", "CREATE ", "WHERE ", "JOIN ")
PY_COMPARE = {
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
}
PY_SYMBOL = {
    ast.Lt: "<",
    ast.LtE: "<=",
    ast.Gt: ">",
    ast.GtE: ">=",
    ast.Eq: "==",
    ast.NotEq: "!=",
    ast.In: "in",
    ast.NotIn: "not in",
    ast.Is: "is",
    ast.IsNot: "is not",
}


@dataclass(frozen=True)
class Mutant:
    module: str
    line: int
    change: str
    source: str


def _segment(lines: list[str], node: ast.AST) -> tuple[int, int]:
    """Character offsets of a node in the joined source."""
    starts = [0]
    for text in lines:
        starts.append(starts[-1] + len(text))
    begin = starts[node.lineno - 1] + len(lines[node.lineno - 1].encode()[: node.col_offset].decode())
    end = starts[node.end_lineno - 1] + len(lines[node.end_lineno - 1].encode()[: node.end_col_offset].decode())
    return begin, end


def _docstrings(tree: ast.AST) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                found.add(id(body[0].value))
    return found


def mutants_for(path: Path) -> list[Mutant]:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines(keepends=True)
    tree = ast.parse(source)
    skip = _docstrings(tree)
    name = path.name
    out: list[Mutant] = []

    def add(begin: int, end: int, text: str, line: int, change: str) -> None:
        out.append(Mutant(name, line, change, source[:begin] + text + source[end:]))

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            begin, end = _segment(lines, node)
            raw = source[begin:end]
            if not any(word in raw.upper() for word in SQL_WORDS):
                continue
            for find, replace in SQL_SWAPS:
                at = raw.find(find)
                while at != -1:
                    line = node.lineno + raw.count("\n", 0, at)
                    change = f"SQL {find.strip()} -> {replace.strip() or '(removed)'}"
                    add(begin + at, begin + at + len(find), replace, line, change)
                    at = raw.find(find, at + len(find))
        elif isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in PY_COMPARE:
            old = type(node.ops[0])
            _, left_end = _segment(lines, node.left)
            right_begin, _ = _segment(lines, node.comparators[0])
            new = PY_SYMBOL[PY_COMPARE[old]]
            add(left_end, right_begin, f" {new} ", node.lineno, f"Python {PY_SYMBOL[old]} -> {new}")
        elif isinstance(node, ast.BoolOp):
            old, new = ("and", "or") if isinstance(node.op, ast.And) else ("or", "and")
            for left, right in zip(node.values, node.values[1:], strict=False):
                _, left_end = _segment(lines, left)
                right_begin, _ = _segment(lines, right)
                gap = source[left_end:right_begin]
                if gap.strip() == old:
                    add(left_end, right_begin, gap.replace(old, new), left.end_lineno, f"Python {old} -> {new}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
            begin, end = _segment(lines, node)
            add(begin, end, str(not node.value), node.lineno, f"Python {node.value} -> {not node.value}")
    valid = []
    for mutant in out:
        try:
            ast.parse(mutant.source)
        except SyntaxError:
            continue
        valid.append(mutant)
    return sorted(valid, key=lambda m: (m.line, m.change))


def _run(workdir: Path, mutant: Mutant) -> bool:
    """Return True when the hidden tests catch the mutant."""
    target = workdir / "warehouse" / mutant.module
    original = target.read_text(encoding="utf-8")
    target.write_text(mutant.source, encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(workdir), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        done = subprocess.run(
            [sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "tests"],
            cwd=workdir,
            env=env,
            capture_output=True,
            timeout=TIMEOUT_S,
            check=False,
        )
        return done.returncode != 0
    except subprocess.TimeoutExpired:
        return True
    finally:
        target.write_text(original, encoding="utf-8")


def _worker(args: tuple[Path, list[Mutant]]) -> list[tuple[Mutant, bool]]:
    workdir, batch = args
    return [(mutant, _run(workdir, mutant)) for mutant in batch]


def run(only: str | None, jobs: int) -> dict:
    modules = sorted(
        p for p in (NORTHWIND / "warehouse").glob("*.py") if p.name != "__init__.py" and p.name not in DOCKER_ONLY
    )
    if only:
        modules = [p for p in modules if p.name == only]
    mutants = [m for path in modules for m in mutants_for(path)]
    with tempfile.TemporaryDirectory(prefix="flowsmith-mutation-") as tmp:
        copies = []
        for index in range(jobs):
            copy = Path(tmp) / f"w{index}"
            shutil.copytree(NORTHWIND, copy, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
            copies.append(copy)
        clean = subprocess.run(
            [sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "tests"],
            cwd=copies[0],
            env={**os.environ, "PYTHONPATH": str(copies[0])},
            capture_output=True,
            check=False,
        )
        if clean.returncode != 0:
            raise SystemExit("the hidden tests fail before any mutation; fix that first")
        batches = [(copies[i], mutants[i::jobs]) for i in range(jobs)]
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            results = [pair for batch in pool.map(_worker, batches) for pair in batch]
    by_module: dict[str, dict] = {}
    for mutant, killed in sorted(results, key=lambda r: (r[0].module, r[0].line, r[0].change)):
        entry = by_module.setdefault(mutant.module, {"mutants": 0, "killed": 0, "survivors": []})
        entry["mutants"] += 1
        if killed:
            entry["killed"] += 1
        else:
            entry["survivors"].append({"line": mutant.line, "change": mutant.change})
    total = sum(e["mutants"] for e in by_module.values())
    killed = sum(e["killed"] for e in by_module.values())
    return {
        "mutants": total,
        "killed": killed,
        "survived": total - killed,
        "kill_rate": round(killed / total, 3) if total else None,
        "not_mutated": DOCKER_ONLY,
        "modules": by_module,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", help="one module file name, for example cdc.py")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    args = parser.parse_args(argv)
    report = run(args.only, args.jobs)
    if args.only:
        print(json.dumps(report, indent=2))
        return 0
    OUT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"{report['killed']}/{report['mutants']} mutants killed ({report['kill_rate']:.1%}); wrote docs/mutation.json"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
