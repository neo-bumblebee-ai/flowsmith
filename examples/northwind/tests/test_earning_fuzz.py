"""Random premium feeds. Every feed stays inside what the spec defines."""

from __future__ import annotations

import random
from datetime import date, timedelta
from functools import cache

import duckdb
import pytest
from fuzz_support import attempt, check
from warehouse.earning import build_earned_premium, build_unearned

SPEC = "earned_premium"
SEED = 1301
CASES = 60
PARTS = ("layers", "months", "rejects", "rerun", "unearned")
LENGTHS = (1, 2, 28, 29, 30, 31, 59, 90, 92, 181, 365, 366, 400)
CENTS = (1, 5, 33333, 99999, 100000)


def _amount(rng: random.Random, signed: bool) -> str:
    cents = rng.choice([*CENTS, rng.randint(1, 500000), rng.randint(1, 5000)])
    if signed and rng.random() < 0.4:
        cents = -cents
    return f"{cents // 100}.{cents % 100:02d}" if cents >= 0 else f"-{-cents // 100}.{-cents % 100:02d}"


def _effective(rng: random.Random, start: date, end: date) -> str:
    roll = rng.random()
    if roll < 0.10:
        day = start
    elif roll < 0.17:
        day = end
    elif roll < 0.22:
        day = start - timedelta(days=rng.randint(1, 5))
    elif roll < 0.27:
        day = end + timedelta(days=rng.randint(0, 5))
    elif roll < 0.35:
        day = end - timedelta(days=1)
    else:
        day = start + timedelta(days=rng.randint(0, max(0, (end - start).days - 1)))
    return day.isoformat()


def _feed(rng: random.Random) -> dict:
    numbers = iter(rng.sample(range(1, 400), 40))
    rows: list[list[str]] = []

    def add(policy: str, kind: str, effective: str, start: str, end: str, amount: str, currency: str) -> None:
        rows.append([f"T{next(numbers):03d}", policy, kind, effective, start, end, amount, currency])

    for number in range(rng.randint(1, 4)):
        policy = f"P{number}"
        currency = rng.choice(["USD", "EUR"])
        other = "EUR" if currency == "USD" else "USD"
        start = date(2023, 6, 1) + timedelta(days=rng.randint(0, 500))
        end = start + timedelta(days=rng.choice([*LENGTHS, rng.randint(1, 420)]))
        for position in range(rng.choices([0, 1, 2], [1, 8, 2])[0]):
            first, last = start, end
            roll = rng.random()
            if roll < 0.08:
                last = first
            elif roll < 0.12:
                last = first - timedelta(days=3)
            elif roll < 0.17:
                blank_start = rng.random() < 0.5
                add(
                    policy,
                    "new",
                    start.isoformat(),
                    "" if blank_start else first.isoformat(),
                    last.isoformat() if blank_start else "",
                    _amount(rng, False),
                    currency,
                )
                continue
            elif position == 1 and roll < 0.5:
                first = start + timedelta(days=rng.randint(-20, 20))
                last = first + timedelta(days=rng.randint(1, 300))
            add(policy, "new", first.isoformat(), first.isoformat(), last.isoformat(), _amount(rng, False), currency)
        for _ in range(rng.choices([0, 1, 2, 3], [3, 4, 3, 1])[0]):
            add(
                policy,
                "endorsement",
                _effective(rng, start, end),
                "",
                "",
                _amount(rng, True),
                currency if rng.random() < 0.85 else other,
            )
        for _ in range(rng.choices([0, 1, 2, 3], [5, 4, 2, 1])[0]):
            add(policy, "cancel", _effective(rng, start, end), "", "", "", currency if rng.random() < 0.8 else other)
        if rng.random() < 0.1:
            add(policy, rng.choice(["refund", "NEW", "renewal"]), start.isoformat(), "", "", "1.00", currency)
    rng.shuffle(rows)
    dates = [(date(2023, 6, 1) + timedelta(days=rng.randint(-30, 1000))).isoformat() for _ in range(2)]
    return {"rows": rows, "as_of": dates}


@cache
def _cases() -> list[dict]:
    rng = random.Random(SEED)
    return [_feed(rng) for _ in range(CASES)]


def _rows(con, sql: str):
    return attempt(lambda: con.execute(sql).fetchall())


def _rejects(con):
    if not con.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'error_reject'").fetchall():
        return []
    return _rows(con, "SELECT record_key, rule_id, source, status FROM error_reject ORDER BY record_key, rule_id")


def _run(case: dict) -> dict:
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE stg_premium_txn (txn_id VARCHAR, policy_id VARCHAR, txn_type VARCHAR, effective_date VARCHAR, "
        "term_start VARCHAR, term_end VARCHAR, amount VARCHAR, currency_code VARCHAR)"
    )
    if case["rows"]:
        con.executemany("INSERT INTO stg_premium_txn VALUES (?, ?, ?, ?, ?, ?, ?, ?)", case["rows"])
    layers = (
        "SELECT txn_id, policy_id, currency_code, amount, CAST(earn_from AS VARCHAR), CAST(earn_to AS VARCHAR), "
        "layer_days, earned_days, earned_amount, return_amount, batch_id FROM fact_premium_layer ORDER BY txn_id"
    )
    months = (
        "SELECT policy_id, CAST(month_end AS VARCHAR), currency_code, earned_amount, batch_id "
        "FROM fact_earned_premium_month ORDER BY policy_id, month_end"
    )
    result = {
        "layers": [attempt(lambda: build_earned_premium(con, "b1")), _rows(con, layers)],
        "months": _rows(con, months),
        "rejects": _rejects(con),
    }
    result["rerun"] = [
        attempt(lambda: build_earned_premium(con, "b2")),
        _rows(con, layers),
        _rows(con, months),
        _rejects(con),
    ]
    unearned = (
        "SELECT policy_id, currency_code, CAST(as_of AS VARCHAR), written_amount, earned_to_date, unearned_amount "
        "FROM mart_unearned_premium ORDER BY policy_id, currency_code"
    )
    result["unearned"] = [[attempt(lambda: build_unearned(con, day)), _rows(con, unearned)] for day in case["as_of"]]  # noqa: B023
    con.close()
    return result


@cache
def _results() -> list[dict]:
    return [_run(case) for case in _cases()]


@pytest.mark.parametrize("part", PARTS)
def test_random_feeds_match_the_reference(part: str) -> None:
    check(SPEC, part, _cases(), _results())
