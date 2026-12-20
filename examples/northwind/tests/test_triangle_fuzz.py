"""Random claim feeds. Every feed stays inside what the spec defines."""

from __future__ import annotations

import random
from datetime import date, timedelta
from functools import cache

import duckdb
import pytest
from fuzz_support import attempt, check
from warehouse.triangle import build_triangle

SPEC = "loss_triangle"
SEED = 1503
CASES = 60
PARTS = ("triangle", "development", "ultimate")
BASE = date(2023, 10, 1)
VALUATIONS = [date(2024, 6, 30), date(2024, 7, 31), date(2024, 3, 15), date(2024, 1, 1), date(2024, 12, 31)]


def _feed(rng: random.Random) -> dict:
    rows: list[list] = []
    for number in range(rng.randint(0, 8)):
        claim = f"C{number}"
        reported = BASE + timedelta(days=rng.randint(0, 300))
        for _ in range(rng.choices([0, 1, 2], [1, 8, 2])[0]):
            day = reported + timedelta(days=rng.choice([0, 0, 0, rng.randint(0, 80)]))
            rows.append([claim, "reported", "0.00", day.isoformat()])
        for _ in range(rng.choices([0, 1, 2, 3, 4], [2, 3, 3, 2, 1])[0]):
            cents = rng.randint(100, 50000)
            sign = "-" if rng.random() < 0.15 else ""
            day = reported + timedelta(days=rng.randint(-40, 260))
            rows.append([claim, "paid", f"{sign}{cents // 100}.{cents % 100:02d}", day.isoformat()])
        if rng.random() < 0.3:
            day = reported + timedelta(days=rng.randint(0, 100))
            rows.append([claim, rng.choice(["reserve", "closed"]), "50.00", day.isoformat()])
    rng.shuffle(rows)
    as_of = rng.choice([*VALUATIONS, BASE + timedelta(days=rng.randint(0, 420))])
    return {
        "rows": rows,
        "as_of": as_of.isoformat(),
        "at_type": rng.choice(["DATE", "TIMESTAMP"]),
        "amount_type": rng.choice(["DOUBLE", "DECIMAL(18,2)"]),
        "source": rng.choice(["fact_claim", "fact_claim", "stg_claim_moves"]),
    }


@cache
def _cases() -> list[dict]:
    rng = random.Random(SEED)
    return [_feed(rng) for _ in range(CASES)]


def _run(case: dict) -> dict:
    con = duckdb.connect()
    source = case["source"]
    con.execute(
        f"CREATE TABLE {source} (claim_txn_id VARCHAR, claim_id VARCHAR, txn_type VARCHAR, "
        f"amount {case['amount_type']}, txn_at {case['at_type']})"
    )
    for index, (claim, kind, amount, day) in enumerate(case["rows"]):
        stamp = day if case["at_type"] == "DATE" else f"{day} {(index * 7) % 24:02d}:30:00"
        con.execute(
            f"INSERT INTO {source} VALUES (?, ?, ?, CAST(? AS {case['amount_type']}), CAST(? AS {case['at_type']}))",
            [f"X{index:03d}", claim, kind, amount, stamp],
        )

    def build():
        if source == "fact_claim":
            return build_triangle(con, case["as_of"])
        return build_triangle(con, case["as_of"], source_table=source)

    def rows(sql: str):
        return attempt(lambda: con.execute(sql).fetchall())

    counts = attempt(build)
    result = {
        "triangle": [
            counts,
            rows(
                "SELECT CAST(origin_month AS VARCHAR), dev_month, incremental_paid, cumulative_paid, paid_claims "
                "FROM mart_loss_triangle ORDER BY origin_month, dev_month"
            ),
        ],
        "development": rows(
            "SELECT dev_month, origins, from_paid, to_paid, factor FROM mart_loss_development ORDER BY dev_month"
        ),
        "ultimate": rows(
            "SELECT CAST(origin_month AS VARCHAR), latest_dev, paid_to_date, cdf, ultimate, ibnr "
            "FROM mart_loss_ultimate ORDER BY origin_month"
        ),
    }
    con.close()
    return result


@cache
def _results() -> list[dict]:
    return [_run(case) for case in _cases()]


@pytest.mark.parametrize("part", PARTS)
def test_random_feeds_match_the_reference(part: str) -> None:
    check(SPEC, part, _cases(), _results())
