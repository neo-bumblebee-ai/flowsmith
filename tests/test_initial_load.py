"""The bulk history load must leave exactly the tables the row-at-a-time load leaves."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NORTHWIND = ROOT / "examples" / "northwind"
for folder in (NORTHWIND, ROOT / "scripts"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import northwind_book as nb  # noqa: E402
from initial_load import initial_load  # noqa: E402
from warehouse.daily import run_daily  # noqa: E402
from warehouse.sqlutil import connect  # noqa: E402

RULES = NORTHWIND / "dq" / "rules.yaml"
CLOCK = {"batch_control": ("started_at", "finished_at")}


def _tables(db: Path) -> dict[str, list[tuple]]:
    """Every table in the warehouse as sorted rows, without the wall-clock columns."""
    con = connect(db)
    try:
        names = [
            row[0] for row in con.execute("SELECT table_name FROM information_schema.tables ORDER BY 1").fetchall()
        ]
        out = {}
        for name in names:
            skip = ", ".join(CLOCK.get(name, ()))
            rows = con.execute(f'SELECT * {f"EXCLUDE ({skip})" if skip else ""} FROM "{name}"').fetchall()
            out[name] = sorted(rows, key=repr)
        return out
    finally:
        con.close()


def _load(work: Path, data: Path, mode: str, batch_id: str = "initial") -> Path:
    db = work / mode / "northwind.duckdb"
    db.parent.mkdir(parents=True)
    result = initial_load(db, data, batch_id, mode=mode, rules_path=RULES, outbox=db.parent / "outbox", notifiers=[])
    assert result["mode"] == mode
    return db


def _same(row_db: Path, bulk_db: Path) -> dict[str, list[tuple]]:
    row, bulk = _tables(row_db), _tables(bulk_db)
    assert list(row) == list(bulk)
    for name in row:
        assert row[name] == bulk[name], f"{name} differs between the row load and the bulk load"
    return row


def _add_hard_rows(data: Path) -> None:
    """Rows the generator does not make: repeated keys, a limit of zero, exposure over its limit."""

    def extend(name: str, make) -> None:
        path = data / f"{name}.csv"
        lines = path.read_text(encoding="utf-8").splitlines()
        first = lines[1].split(",")
        path.write_text("\n".join([*lines, *(",".join(row) for row in make(first))]) + "\n", encoding="utf-8")

    def exposure(row: list[str]) -> list[list[str]]:
        month, holder, buyer, policy, limit, _used, currency, _flag = row
        over = str(int(limit) + 500)
        return [
            ["2024-01-31", holder, buyer, policy, limit, over, currency, "false"],  # over the limit, no flag
            ["2024-02-29", holder, buyer, policy, limit, over, currency, " TRUE "],  # over the limit, flagged
            ["2024-03-31", holder, "BY-NOBODY", policy, limit, "10", currency, "false"],  # unknown buyer
            ["2024-04-30", holder, buyer, policy, "0", "0", currency, "false"],  # no limit, so no utilization
            [month, holder, buyer, policy, limit, "1234", currency, "false"],  # the same key again
        ]

    extend("exposure_month", exposure)
    extend("premiums", lambda row: [[*row[:3], "777.25", row[4], row[5]]])
    extend("claims", lambda row: [[*row[:4], "55.50", row[5]]])
    extend("credit_decisions", lambda row: [[*row[:4], "4321", *row[5:]]])


@pytest.fixture(scope="module")
def book() -> nb.Book:
    return nb.Book(policyholders=60, policies=140, buyers=80)


def test_bulk_matches_row_on_the_sample_extracts(tmp_path: Path) -> None:
    tables = _same(_load(tmp_path, NORTHWIND / "data", "row"), _load(tmp_path, NORTHWIND / "data", "bulk"))
    assert tables["fact_premium"]


def test_bulk_matches_row_on_a_generated_book(tmp_path: Path, book: nb.Book) -> None:
    """The generated book has rejects, late premiums and SCD2 history, so every branch is compared."""
    data = tmp_path / "data"
    nb.write_extracts(book, data, nb.BATCH_DAYS[0])
    _add_hard_rows(data)
    tables = _same(_load(tmp_path, data, "row"), _load(tmp_path, data, "bulk"))
    rules = {row[2] for row in tables["error_reject"]}
    assert {"premium_amount_non_negative", "claim_type_allowed", "claim_policy_fk"} <= rules
    assert {"decision_party_fk", "exposure_within_limit", "exposure_party_fk"} <= rules
    assert any(row[11] is None for row in tables["fact_credit_exposure_month"])
    for fact, column, value in (
        ("fact_premium", 10, 777.25),
        ("fact_claim", 5, 55.5),
        ("fact_credit_decision", 6, 4321.0),
        ("fact_credit_exposure_month", 10, 1234.0),
    ):
        assert any(row[column] == value for row in tables[fact]), f"{fact}: the later row must win"
    assert tables["late_arriving"]
    assert len(tables["fact_premium"]) > 1000


def test_daily_loads_carry_on_after_a_bulk_history_load(tmp_path: Path, book: nb.Book) -> None:
    """Bulk for the history, then the normal daily run. The week ends the same as all-row."""
    dbs = {}
    for mode in ("row", "bulk"):
        work = tmp_path / mode
        db, data, inbox = work / "northwind.duckdb", work / "data", work / "inbox"
        for index, day in enumerate(nb.BATCH_DAYS[:3]):
            if data.exists():
                shutil.rmtree(data)
            nb.write_extracts(book, data, day)
            nb.write_inbox(book, inbox, day)
            if index == 0 and mode == "bulk":
                initial_load(
                    db, data, day.isoformat(), mode="bulk", rules_path=RULES, outbox=work / "out", notifiers=[]
                )
            run_daily(db, data, day.isoformat(), rules_path=RULES, outbox=work / "out", inbox=inbox, notifiers=[])
        dbs[mode] = db
    _same(dbs["row"], dbs["bulk"])


def test_a_bulk_load_can_be_run_again(tmp_path: Path) -> None:
    db = _load(tmp_path, NORTHWIND / "data", "bulk")
    before = _tables(db)
    again = initial_load(
        db, NORTHWIND / "data", "initial", mode="bulk", rules_path=RULES, outbox=tmp_path / "o", notifiers=[]
    )
    assert again["steps_ran"] == []
    assert _tables(db) == before


def test_an_unknown_mode_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="mode must be one of"):
        initial_load(
            tmp_path / "x.duckdb", NORTHWIND / "data", "initial", mode="fast", rules_path=RULES, outbox=tmp_path
        )


@pytest.mark.parametrize("mode", ["row", "bulk"])
def test_a_missing_amount_stops_the_load_in_both_modes(tmp_path: Path, mode: str) -> None:
    data = tmp_path / "data"
    shutil.copytree(NORTHWIND / "data", data)
    lines = (data / "premiums.csv").read_text(encoding="utf-8").splitlines()
    cells = lines[1].split(",")
    cells[3] = ""
    lines[1] = ",".join(cells)
    (data / "premiums.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises((TypeError, ValueError)):
        _load(tmp_path, data, mode)
