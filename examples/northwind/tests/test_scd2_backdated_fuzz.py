"""Random SCD2 histories and backdated feeds. Every feed stays inside what the spec defines."""

from __future__ import annotations

import random
from datetime import date, timedelta
from functools import cache

import duckdb
import pytest
from fuzz_support import attempt, check
from warehouse.scd2_backdated import apply_backdated, rekey_facts

SPEC = "scd2_backdated"
SEED = 1402
CASES = 60
PARTS = ("history", "rerun", "facts")
MONTHS = [date(2024, month, 1) for month in range(1, 13)]
EXTRA = [date(2023, 11, 1), date(2024, 3, 15), date(2025, 2, 1)]
NAMES = ["Ann", "Bob"]
COUNTRIES = ["US", "CA", "GB"]


def _history(rng: random.Random) -> list[list]:
    """A valid starting history: no overlaps, and no two touching versions with equal values."""
    rows: list[list] = []
    keys = iter(rng.sample(range(1, 30), 20))
    for number in range(4):
        versions = rng.choices([0, 1, 2, 3, 4], [1, 3, 3, 2, 1])[0]
        cursor = rng.choice(MONTHS[:6])
        before: tuple[str, str] | None = None
        touching = False
        for position in range(versions):
            if position and rng.random() < 0.35:
                later = [month for month in MONTHS if month > cursor]
                if not later:
                    break
                cursor = rng.choice(later[:2])
                touching = False
            ends = [month for month in MONTHS if month > cursor]
            if not ends:
                break
            end = None if position == versions - 1 and rng.random() < 0.7 else rng.choice(ends[:3])
            values = (rng.choice(NAMES), rng.choice(COUNTRIES))
            if touching and values == before:
                values = (values[0], COUNTRIES[(COUNTRIES.index(values[1]) + 1) % 3])
            rows.append(
                [next(keys), f"K{number}", *values, cursor.isoformat(), end.isoformat() if end else None, end is None]
            )
            if end is None:
                break
            cursor, before, touching = end, values, True
    return rows


def _feed(rng: random.Random) -> dict:
    history = _history(rng)
    changes = [
        [f"K{rng.randint(0, 4)}", rng.choice(NAMES), rng.choice(COUNTRIES), rng.choice([*MONTHS, *EXTRA]).isoformat()]
        for _ in range(rng.randint(1, 9))
    ]
    facts = [
        [
            index,
            f"K{rng.randint(0, 5)}",
            (date(2023, 10, 1) + timedelta(days=rng.randint(0, 520))).isoformat(),
            rng.choice([None, rng.randint(1, 32)]),
        ]
        for index in range(rng.randint(0, 12))
    ]
    for _ in range(rng.randint(0, 3)):
        facts.append([len(facts), f"K{rng.randint(0, 4)}", rng.choice(MONTHS).isoformat(), None])
    return {
        "history": history,
        "changes": changes,
        "facts": facts,
        "when_type": rng.choice(["DATE", "TIMESTAMP", "VARCHAR"]),
    }


@cache
def _cases() -> list[dict]:
    rng = random.Random(SEED)
    return [_feed(rng) for _ in range(CASES)]


def _run(case: dict) -> dict:
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE dim_holder (holder_sk BIGINT, holder_id VARCHAR, name VARCHAR, country_code VARCHAR, "
        "effective_from TIMESTAMP, effective_to TIMESTAMP, is_current BOOLEAN)"
    )
    if case["history"]:
        con.executemany(
            "INSERT INTO dim_holder VALUES (?, ?, ?, ?, CAST(? AS TIMESTAMP), CAST(? AS TIMESTAMP), ?)", case["history"]
        )
    con.execute(
        f"CREATE TABLE stg_holder_changes (holder_id VARCHAR, name VARCHAR, country_code VARCHAR, "
        f"effective_at {case['when_type']})"
    )
    con.executemany(f"INSERT INTO stg_holder_changes VALUES (?, ?, ?, CAST(? AS {case['when_type']}))", case["changes"])
    con.execute("CREATE TABLE fact_visit (visit_id INTEGER, holder_id VARCHAR, visit_date DATE, holder_sk BIGINT)")
    if case["facts"]:
        con.executemany("INSERT INTO fact_visit VALUES (?, ?, CAST(? AS DATE), ?)", case["facts"])

    def apply():
        return apply_backdated(
            con,
            dest="dim_holder",
            key="holder_id",
            attrs=["name", "country_code"],
            sk="holder_sk",
            changes="stg_holder_changes",
        )

    def rekey():
        return rekey_facts(
            con,
            fact="fact_visit",
            fact_key="holder_id",
            fact_date="visit_date",
            fact_sk="holder_sk",
            dim="dim_holder",
            dim_key="holder_id",
            dim_sk="holder_sk",
        )

    def history():
        return attempt(
            lambda: con.execute(
                "SELECT holder_sk, holder_id, name, country_code, CAST(effective_from AS VARCHAR), "
                "CAST(effective_to AS VARCHAR), is_current FROM dim_holder ORDER BY holder_id, effective_from"
            ).fetchall()
        )

    def facts():
        return attempt(lambda: con.execute("SELECT visit_id, holder_sk FROM fact_visit ORDER BY visit_id").fetchall())

    result = {"history": [attempt(apply), history()]}
    result["facts"] = [attempt(rekey), facts(), attempt(rekey)]
    result["rerun"] = [attempt(apply), history()]
    con.close()
    return result


@cache
def _results() -> list[dict]:
    return [_run(case) for case in _cases()]


@pytest.mark.parametrize("part", PARTS)
def test_random_feeds_match_the_reference(part: str) -> None:
    check(SPEC, part, _cases(), _results())
