"""Generate a synthetic Northwind Assurance book for 2024 (no model calls, no real data).

The sample files in ``examples/northwind/data`` are small on purpose: every row is there to
test one rule. This module writes the same feeds at the size of a small insurer's first year,
so the reports have something to show: about 1,000 policies, three lines of business, three
currencies, claims that develop over months, and buyers whose credit use moves.

Everything comes from one seed. Only ``random.Random.random`` and exact arithmetic are used,
so the files are byte-identical on every machine and Python version.

    uv run python scripts/northwind_book.py --out runs/book     write the feeds for a look
"""

from __future__ import annotations

import argparse
import csv
import math
import random
from datetime import date, timedelta
from pathlib import Path

SEED = 20241231
VALUATION = date(2024, 12, 31)
YEAR_START = date(2024, 1, 1)
# Business days of the closing week. The first one is the initial full load.
BATCH_DAYS = (date(2024, 12, 23), date(2024, 12, 24), date(2024, 12, 27), date(2024, 12, 30), date(2024, 12, 31))

N_POLICYHOLDERS = 420
N_POLICIES = 1000
N_BUYERS = 520

COUNTRIES = [
    ("US", "United States", "Americas", "USD", 26),
    ("CA", "Canada", "Americas", "USD", 6),
    ("GB", "United Kingdom", "Europe", "GBP", 16),
    ("IE", "Ireland", "Europe", "EUR", 4),
    ("DE", "Germany", "Europe", "EUR", 16),
    ("FR", "France", "Europe", "EUR", 12),
    ("NL", "Netherlands", "Europe", "EUR", 8),
    ("ES", "Spain", "Europe", "EUR", 6),
    ("IT", "Italy", "Europe", "EUR", 6),
]
CURRENCIES = [("USD", "US Dollar"), ("EUR", "Euro"), ("GBP", "Pound Sterling")]
# product_code, line of business, share of policies, base annual premium, claims per policy, severity scale
PRODUCTS = [
    ("TC", "trade_credit", 44, 42000, 0.34, 0.50),
    ("PR", "property", 36, 26000, 0.22, 0.52),
    ("CA", "casualty", 20, 61000, 0.40, 0.56),
]
INDUSTRIES = [
    "timber",
    "metals",
    "ceramics",
    "agriculture",
    "textiles",
    "machinery",
    "chemicals",
    "packaging",
    "electronics",
    "furniture",
    "food",
    "logistics",
]
GRADES = [("A", 20, 0.34), ("BBB", 30, 0.44), ("BB", 28, 0.55), ("B", 16, 0.66), ("CCC", 6, 0.82)]
_FIRST = [
    "Amber",
    "Birch",
    "Cinder",
    "Dapple",
    "Ember",
    "Fallow",
    "Gable",
    "Harbor",
    "Indigo",
    "Juniper",
    "Kestrel",
    "Lantern",
    "Marrow",
    "Nettle",
    "Orchard",
    "Pewter",
    "Quill",
    "Russet",
    "Saffron",
    "Tallow",
    "Umber",
    "Vesper",
    "Willow",
    "Yarrow",
]
_SECOND = [
    "brook",
    "croft",
    "dale",
    "fold",
    "gate",
    "holt",
    "mere",
    "moor",
    "ridge",
    "stead",
    "thorpe",
    "wick",
]
_HOLDER_KIND = ["Holdings", "Group", "Supply", "Works", "Partners", "Industries"]
_BUYER_KIND = ["Trading", "Wholesale", "Stores", "Imports", "Retail", "Distribution"]
_BROKERS = [
    "Lumen Brokerage",
    "Copperline Partners",
    "Tidewater Risk",
    "Fernhill Cover",
    "Northgate Placement",
    "Sablewood Brokers",
    "Ironbridge Risk",
    "Halcyon Cover",
]


class Rng:
    """A small wrapper that only ever calls ``random()``, which is stable across Python versions."""

    def __init__(self, seed: int) -> None:
        self._rng = random.Random(seed)

    def u(self) -> float:
        return self._rng.random()

    def cube(self) -> float:
        """A value in [0, 1) skewed towards zero. Plain multiplication: ``**`` can differ by platform."""
        value = self.u()
        return value * value * value

    def between(self, low: int, high: int) -> int:
        return low + int(self.u() * (high - low + 1))

    def pick(self, items: list):
        return items[int(self.u() * len(items))]

    def weighted(self, items: list, weights: list[int]):
        point = self.u() * sum(weights)
        for item, weight in zip(items, weights, strict=True):
            point -= weight
            if point < 0:
                return item
        return items[-1]

    def chance(self, probability: float) -> bool:
        return self.u() < probability


def _money(value: float) -> str:
    return f"{round(value * 100) / 100:.2f}"


def _month_end(day: date) -> date:
    following = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    return following - timedelta(days=1)


def _next_year(day: date) -> date:
    return date(day.year + 1, 3, 1) if (day.month, day.day) == (2, 29) else date(day.year + 1, day.month, day.day)


def _month_ends(first: date, last: date, *, partial: bool = False) -> list[date]:
    """Month ends from ``first`` to ``last``. With ``partial``, the month ``last`` falls in counts too."""
    out, cursor = [], _month_end(first)
    while cursor <= (_month_end(last) if partial else last):
        out.append(cursor)
        cursor = _month_end(cursor + timedelta(days=1))
    return out


def _name(rng: Rng, kinds: list[str], used: set[str]) -> str:
    crowded = len(used) >= len(_FIRST) * len(_SECOND) * len(kinds) // 2
    while True:
        name = f"{rng.pick(_FIRST)}{rng.pick(_SECOND)} {rng.pick(kinds)}"
        if crowded:  # a larger book runs out of distinct names, so number them
            name = f"{name} {len(used) + 1}"
        if name not in used:
            used.add(name)
            return name


class Book:
    """Every feed of the year as lists of rows, each with the day it became known."""

    def __init__(
        self,
        seed: int = SEED,
        *,
        policyholders: int = N_POLICYHOLDERS,
        policies: int = N_POLICIES,
        buyers: int = N_BUYERS,
    ) -> None:
        self.rng = Rng(seed)
        self.n_policyholders, self.n_policies, self.n_buyers = policyholders, policies, buyers
        self.policyholders: list[tuple[date, list]] = []
        self.buyers: list[tuple[date, list]] = []
        self.policies: list[tuple[date, list]] = []
        self.credit_limits: list[tuple[date, list]] = []
        self.credit_decisions: list[tuple[date, list]] = []
        self.exposure: list[tuple[date, list]] = []
        self.premiums: list[tuple[date, list]] = []
        self.premium_txn: list[tuple[date, list]] = []
        self.claims: list[tuple[date, list]] = []
        self.cdc: list[tuple[date, list]] = []
        self.holder_changes: list[tuple[date, list]] = []
        self.adjustments: list[tuple[date, list]] = []
        self._holders()
        self._buyers()
        self._policies_and_premiums()
        self._claims()
        self._credit()
        self._errors()
        self._inbox()

    # -- parties -----------------------------------------------------------------------

    def _holders(self) -> None:
        rng, used = self.rng, set()
        self.holder_info: dict[str, tuple[str, str]] = {}
        codes = [row[0] for row in COUNTRIES]
        weights = [row[4] for row in COUNTRIES]
        for number in range(1, self.n_policyholders + 1):
            holder_id = f"PH{number:04d}"
            name, country = _name(rng, _HOLDER_KIND, used), rng.weighted(codes, weights)
            self.holder_info[holder_id] = (name, country)
            self.policyholders.append((YEAR_START, [holder_id, name, country, YEAR_START.isoformat()]))
            if rng.chance(0.07):
                moved = YEAR_START + timedelta(days=rng.between(40, 330))
                self.policyholders.append((moved, [holder_id, name, rng.weighted(codes, weights), moved.isoformat()]))

    def _buyers(self) -> None:
        rng, used = self.rng, set()
        self.buyer_grade: dict[str, str] = {}
        codes = [row[0] for row in COUNTRIES]
        weights = [row[4] for row in COUNTRIES]
        grades = [row[0] for row in GRADES]
        grade_weights = [row[1] for row in GRADES]
        for number in range(1, self.n_buyers + 1):
            buyer_id = f"BY{number:04d}"
            name, country = _name(rng, _BUYER_KIND, used), rng.weighted(codes, weights)
            industry, grade = rng.pick(INDUSTRIES), rng.weighted(grades, grade_weights)
            self.buyers.append((YEAR_START, [buyer_id, name, country, industry, grade, YEAR_START.isoformat()]))
            if rng.chance(0.12):
                index = grades.index(grade)
                index = min(len(grades) - 1, index + 1) if rng.chance(0.65) else max(0, index - 1)
                if grades[index] != grade:
                    grade = grades[index]
                    when = YEAR_START + timedelta(days=rng.between(45, 320))
                    self.buyers.append((when, [buyer_id, name, country, industry, grade, when.isoformat()]))
            self.buyer_grade[buyer_id] = grade

    # -- policies, the premium ledger and the premium postings --------------------------

    def _policies_and_premiums(self) -> None:
        rng = self.rng
        currency_of = {row[0]: row[3] for row in COUNTRIES}
        codes = [row[0] for row in PRODUCTS]
        shares = [row[2] for row in PRODUCTS]
        base = {row[0]: row[3] for row in PRODUCTS}
        brokers = [f"BR{n:03d}" for n in range(1, len(_BROKERS) + 1)]
        broker_weights = [30, 22, 14, 10, 9, 7, 5, 3]
        starts = [date(2024, 1, 1), date(2024, 4, 1), date(2024, 7, 1), date(2024, 10, 1), None]
        self.policy_info: dict[str, dict] = {}
        txn_no = premium_no = 0
        earned_by_month: dict[tuple[str, date], float] = {}
        for number in range(1, self.n_policies + 1):
            policy_id = f"POL{number:05d}"
            holder_id = f"PH{rng.between(1, self.n_policyholders):04d}"
            product = rng.weighted(codes, shares)
            currency = currency_of[self.holder_info[holder_id][1]]
            inception = rng.weighted(starts, [26, 10, 17, 7, 40]) or YEAR_START + timedelta(days=rng.between(1, 334))
            broker = rng.weighted(brokers, broker_weights)
            annual = round(base[product] * (0.3 + 5.2 * rng.cube()) / 50) * 50
            term_end = _next_year(inception)
            row = [policy_id, holder_id, product, broker, currency, "active", inception.isoformat()]
            self.policies.append((inception, [*row, inception.isoformat()]))
            cancelled = None
            if rng.chance(0.035):
                cancelled = inception + timedelta(days=rng.between(60, 250))
                cancelled = cancelled if cancelled < VALUATION else None
            if rng.chance(0.06):
                moved = inception + timedelta(days=rng.between(30, 200))
                if moved <= VALUATION and (cancelled is None or moved < cancelled):
                    row[3] = rng.weighted(brokers, broker_weights)
                    self.policies.append((moved, [*row, moved.isoformat()]))
            if cancelled is not None:
                row[5] = "cancelled"
                self.policies.append((cancelled, [*row, cancelled.isoformat()]))
            self.policy_info[policy_id] = {
                "holder": holder_id,
                "product": product,
                "currency": currency,
                "inception": inception,
                "annual": annual,
                "end": cancelled or VALUATION,
            }

            # The ledger: one new transaction, sometimes an endorsement, sometimes a cancellation.
            layers = [(inception, annual)]
            txn_no += 1
            self.premium_txn.append(
                (
                    inception,
                    [
                        f"T{txn_no:06d}",
                        policy_id,
                        "new",
                        inception.isoformat(),
                        inception.isoformat(),
                        term_end.isoformat(),
                        _money(annual),
                        currency,
                    ],
                )
            )
            if rng.chance(0.16):
                when = inception + timedelta(days=rng.between(30, 240))
                if when <= VALUATION and (cancelled is None or when < cancelled):
                    extra = round(annual * (0.05 + 0.2 * rng.u()) / 10) * 10
                    layers.append((when, extra))
                    txn_no += 1
                    self.premium_txn.append(
                        (
                            when,
                            [
                                f"T{txn_no:06d}",
                                policy_id,
                                "endorsement",
                                when.isoformat(),
                                "",
                                "",
                                _money(extra),
                                currency,
                            ],
                        )
                    )
            if cancelled is not None:
                txn_no += 1
                self.premium_txn.append(
                    (cancelled, [f"T{txn_no:06d}", policy_id, "cancel", cancelled.isoformat(), "", "", "", currency])
                )

            # The postings the billing system sends: written in full on the day, earned month by month.
            for start, amount in layers:
                premium_no += 1
                self.premiums.append(
                    (start, [f"PRM{premium_no:06d}", policy_id, start.isoformat(), _money(amount), "0.00", currency])
                )
                stop = min(cancelled or term_end, VALUATION + timedelta(days=1))
                daily = amount / (term_end - start).days
                for month_end in _month_ends(start, stop - timedelta(days=1), partial=True):
                    first = max(start, month_end.replace(day=1))
                    days = (min(month_end + timedelta(days=1), stop) - first).days
                    key = (policy_id, month_end)
                    earned_by_month[key] = earned_by_month.get(key, 0.0) + daily * days
        for (policy_id, month_end), amount in sorted(earned_by_month.items()):
            premium_no += 1
            currency = self.policy_info[policy_id]["currency"]
            self.premiums.append(
                (
                    month_end,
                    [f"PRM{premium_no:06d}", policy_id, month_end.isoformat(), "0.00", _money(amount), currency],
                )
            )
        self._premium_no, self._txn_no = premium_no, txn_no

    # -- claims --------------------------------------------------------------------------

    def _claims(self) -> None:
        rng = self.rng
        rate = {row[0]: row[4] for row in PRODUCTS}
        scale = {row[0]: row[5] for row in PRODUCTS}
        txn_no = claim_no = 0
        self.claim_days: dict[str, list[tuple[date, str, float]]] = {}

        def add(claim_id: str, policy_id: str, kind: str, amount: float, when: date) -> None:
            nonlocal txn_no
            txn_no += 1
            self.claims.append(
                (when, [f"CTX{txn_no:06d}", claim_id, policy_id, kind, _money(amount), when.isoformat()])
            )
            self.claim_days.setdefault(claim_id, []).append((when, kind, amount))

        for policy_id, info in self.policy_info.items():
            window = (info["end"] - info["inception"]).days
            if window < 20:
                continue
            exposure = window / 365
            count = sum(rng.chance(rate[info["product"]] * exposure / 2) for _ in range(4))
            for _ in range(count):
                claim_no += 1
                claim_id = f"CLM{claim_no:05d}"
                reported = info["inception"] + timedelta(days=rng.between(10, window))
                if reported > VALUATION:
                    continue
                size = min(scale[info["product"]] / math.sqrt(1.0 - rng.u() * 0.999), 7.0)
                ultimate = round(info["annual"] * size * (0.5 + rng.u()) / 10) * 10
                reserve = round(ultimate * (0.7 + 0.7 * rng.u()) / 100) * 100
                add(claim_id, policy_id, "reported", 0, reported)
                add(claim_id, policy_id, "reserve", reserve, reported)
                if rng.chance(0.14):
                    closed = reported + timedelta(days=rng.between(20, 90))
                    if closed <= VALUATION:
                        add(claim_id, policy_id, "reserve", 0, closed)
                        add(claim_id, policy_id, "closed", 0, closed)
                    continue
                payments = rng.between(1, 5)
                when, left = reported + timedelta(days=rng.between(6, 75)), ultimate
                for index in range(payments):
                    if when > VALUATION:
                        break
                    last = index == payments - 1
                    paid = left if last else round(left * (0.25 + 0.4 * rng.u()) / 10) * 10
                    left -= paid
                    add(claim_id, policy_id, "paid", paid, when)
                    add(
                        claim_id,
                        policy_id,
                        "reserve",
                        0 if last else round(left * (0.9 + 0.3 * rng.u()) / 100) * 100,
                        when,
                    )
                    if last:
                        closed = when + timedelta(days=rng.between(3, 20))
                        if closed <= VALUATION:
                            add(claim_id, policy_id, "closed", 0, closed)
                    when += timedelta(days=rng.between(25, 75))
        self._claim_txn_no = txn_no

    # -- trade credit: limits, decisions and monthly exposure --------------------------------

    def _credit(self) -> None:
        rng = self.rng
        base_use = {row[0]: row[2] for row in GRADES}
        limit_no = decision_no = 0
        seen: set[tuple[str, str]] = set()
        for policy_id, info in self.policy_info.items():
            if info["product"] != "TC":
                continue
            for _ in range(rng.between(1, 3)):
                buyer_id = f"BY{rng.between(1, self.n_buyers):04d}"
                pair = (buyer_id, info["holder"])
                if pair in seen:
                    continue
                seen.add(pair)
                limit_no += 1
                limit_id = f"CL{limit_no:05d}"
                start = info["inception"] + timedelta(days=rng.between(0, 20))
                if start > VALUATION:
                    continue
                approved = round((25000 + 1475000 * rng.cube()) / 5000) * 5000
                asked = approved if rng.chance(0.7) else round(approved * (1.1 + 0.5 * rng.u()) / 5000) * 5000
                currency = info["currency"]
                self.credit_limits.append(
                    (start, [limit_id, buyer_id, info["holder"], str(approved), currency, start.isoformat()])
                )
                decision_no += 1
                self.credit_decisions.append(
                    (
                        start,
                        [
                            f"CD{decision_no:05d}",
                            buyer_id,
                            info["holder"],
                            str(asked),
                            str(approved),
                            "new",
                            start.isoformat(),
                            "initial facility",
                        ],
                    )
                )
                history = [(start, approved)]
                if rng.chance(0.18):
                    when = start + timedelta(days=rng.between(40, 220))
                    if when <= VALUATION:
                        up = rng.chance(0.6)
                        factor = 1.2 + 0.4 * rng.u() if up else 0.5 + 0.3 * rng.u()
                        revised = round(approved * factor / 5000) * 5000
                        history.append((when, revised))
                        self.credit_limits.append(
                            (when, [limit_id, buyer_id, info["holder"], str(revised), currency, when.isoformat()])
                        )
                        decision_no += 1
                        self.credit_decisions.append(
                            (
                                when,
                                [
                                    f"CD{decision_no:05d}",
                                    buyer_id,
                                    info["holder"],
                                    str(revised if not up else round(revised * 1.1 / 5000) * 5000),
                                    str(revised),
                                    "increase" if up else "reduce",
                                    when.isoformat(),
                                    "trading history" if up else "grade review",
                                ],
                            )
                        )
                use = base_use[self.buyer_grade[buyer_id]] + (rng.u() - 0.5) * 0.3
                for month_end in _month_ends(start, min(info["end"], VALUATION)):
                    limit = [amount for when, amount in history if when <= month_end][-1]
                    use = min(1.32, max(0.03, use + (rng.u() - 0.47) * 0.2))
                    used = round(limit * use / 500) * 500
                    over = used > limit
                    # About one over-limit row in thirty arrives without its flag and is held back.
                    flag = "true" if over and not rng.chance(0.033) else "false"
                    self.exposure.append(
                        (
                            month_end,
                            [
                                month_end.isoformat(),
                                info["holder"],
                                buyer_id,
                                policy_id,
                                str(limit),
                                str(used),
                                currency,
                                flag,
                            ],
                        )
                    )
        self._decision_no = decision_no

    # -- rows a real feed gets wrong --------------------------------------------------------

    def _errors(self) -> None:
        rng = self.rng
        policies = list(self.policy_info)
        for index in range(9):
            policy_id = rng.pick(policies)
            info = self.policy_info[policy_id]
            when = info["inception"] + timedelta(days=rng.between(5, 60))
            if when > VALUATION:
                continue
            self._premium_no += 1
            row = [f"PRM{self._premium_no:06d}", policy_id, when.isoformat(), "0.00", "0.00", info["currency"]]
            if index < 5:
                row[3] = _money(-rng.between(200, 4000))  # a negative amount is rejected
            else:
                early = info["inception"] - timedelta(days=rng.between(2, 9))
                if early < YEAR_START:
                    continue
                when, row[2], row[3] = (
                    early,
                    early.isoformat(),
                    _money(rng.between(500, 9000)),
                )  # before the policy starts
            self.premiums.append((when, row))
        for index in range(7):
            policy_id = rng.pick(policies)
            when = self.policy_info[policy_id]["inception"] + timedelta(days=rng.between(20, 80))
            if when > VALUATION:
                continue
            self._claim_txn_no += 1
            kind = "adjust" if index < 4 else "paid"
            target = policy_id if index < 4 else f"POL9{index:04d}"
            self.claims.append(
                (
                    when,
                    [
                        f"CTX{self._claim_txn_no:06d}",
                        f"CLMX{index:03d}",
                        target,
                        kind,
                        _money(rng.between(300, 5000)),
                        when.isoformat(),
                    ],
                )
            )
        for index in range(3):
            self._decision_no += 1
            when = YEAR_START + timedelta(days=rng.between(60, 300))
            self.credit_decisions.append(
                (
                    when,
                    [
                        f"CD{self._decision_no:05d}",
                        f"BY9{index:03d}",
                        f"PH{rng.between(1, self.n_policyholders):04d}",
                        "50000",
                        "0",
                        "cancel",
                        when.isoformat(),
                        "buyer not on file",
                    ],
                )
            )
        # The ledger gets a few bad transactions too.
        bad = [
            ("endorsement", "wrong currency"),
            ("endorsement", "outside term"),
            ("rebate", "bad type"),
            ("new", "duplicate"),
            ("endorsement", "no policy"),
        ]
        for kind, case in bad * 2:
            policy_id = rng.pick(policies)
            info = self.policy_info[policy_id]
            when = info["inception"] + timedelta(days=rng.between(20, 200))
            if when > VALUATION:
                continue
            currency = info["currency"]
            term = ["", ""]
            if case == "wrong currency":
                currency = "GBP" if currency != "GBP" else "USD"
            elif case == "outside term":
                when = info["inception"] - timedelta(days=rng.between(3, 30))
            elif case == "duplicate":
                term = [info["inception"].isoformat(), date(info["inception"].year + 1, 1, 1).isoformat()]
            elif case == "no policy":
                policy_id = f"POL8{rng.between(1000, 9999)}"
            self._txn_no += 1
            self.premium_txn.append(
                (
                    max(when, YEAR_START),
                    [
                        f"T{self._txn_no:06d}",
                        policy_id,
                        kind,
                        when.isoformat(),
                        *term,
                        _money(rng.between(200, 3000)),
                        currency,
                    ],
                )
            )

    # -- files that land in the inbox during the closing week ---------------------------------

    def _inbox(self) -> None:
        rng = self.rng
        policies = list(self.policy_info)
        adj = 0
        for day in BATCH_DAYS:
            for _ in range(rng.between(18, 34)):
                policy_id = rng.pick(policies)
                info = self.policy_info[policy_id]
                if info["inception"] > day:
                    continue
                adj += 1
                amount = _money(rng.between(150, 2400))
                self.adjustments.append(
                    (day, [f"ADJ{adj:05d}", policy_id, day.isoformat(), amount, amount, info["currency"]])
                )
        # Claim change events for the closing week, with the duplicates and stale events a real feed carries.
        event = 0
        first_day = BATCH_DAYS[0] - timedelta(days=6)
        for claim_id, moves in sorted(self.claim_days.items()):
            recent = [move for move in moves if first_day <= move[0] <= VALUATION]
            if not recent:
                continue
            status = {"reported": "open", "reserve": "reserved", "paid": "paid", "closed": "closed"}
            for seq, (when, kind, amount) in enumerate(moves, start=1):
                if when < first_day:
                    continue
                event += 1
                op = "c" if seq == 1 else "u"
                row = [f"E{event:06d}", claim_id, op, str(seq), status[kind], _money(amount), when.isoformat()]
                self.cdc.append((when, row))
                if rng.chance(0.06):
                    self.cdc.append((when, row))  # delivered twice
                if seq > 1 and rng.chance(0.04):
                    event += 1
                    late = min(when + timedelta(days=1), VALUATION)
                    self.cdc.append(
                        (
                            late,
                            [
                                f"E{event:06d}",
                                claim_id,
                                "u",
                                str(seq - 1),
                                "reserved",
                                _money(amount),
                                late.isoformat(),
                            ],
                        )
                    )
        holders = sorted(self.holder_info)
        codes = [row[0] for row in COUNTRIES]
        for day in BATCH_DAYS:
            for _ in range(rng.between(4, 9)):
                holder_id = rng.pick(holders)
                name = self.holder_info[holder_id][0]
                self.holder_changes.append((day, [holder_id, name, rng.pick(codes), day.isoformat(), "upsert"]))


HEADERS = {
    "policyholders": ["policyholder_id", "name", "country_code", "updated_at"],
    "buyers": ["buyer_id", "legal_name", "country_code", "industry", "risk_grade", "updated_at"],
    "policies": [
        "policy_id",
        "policyholder_id",
        "product_code",
        "broker_id",
        "currency_code",
        "status",
        "inception_date",
        "updated_at",
    ],
    "credit_limits": ["limit_id", "buyer_id", "policyholder_id", "approved_amount", "currency_code", "updated_at"],
    "credit_decisions": [
        "decision_id",
        "buyer_id",
        "policyholder_id",
        "requested_amount",
        "approved_amount",
        "decision_type",
        "decision_date",
        "reason",
    ],
    "exposure_month": [
        "month_end",
        "policyholder_id",
        "buyer_id",
        "policy_id",
        "approved_limit",
        "utilized_amount",
        "currency_code",
        "over_limit_flag",
    ],
    "premiums": ["premium_id", "policy_id", "posted_at", "written_amount", "earned_amount", "currency_code"],
    "premium_txn": [
        "txn_id",
        "policy_id",
        "txn_type",
        "effective_date",
        "term_start",
        "term_end",
        "amount",
        "currency_code",
    ],
    "claims": ["claim_txn_id", "claim_id", "policy_id", "txn_type", "amount", "txn_at"],
}


def _write(path: Path, header: list[str], rows: list[list]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return len(rows)


def write_extracts(book: Book, data_dir: Path, as_of: date) -> dict[str, int]:
    """Write the full extracts as the source systems would send them on ``as_of``."""
    counts = {
        "countries": _write(
            data_dir / "countries.csv", ["country_code", "name", "region"], [list(r[:3]) for r in COUNTRIES]
        ),
        "currencies": _write(data_dir / "currencies.csv", ["currency_code", "name"], [list(r) for r in CURRENCIES]),
        "products": _write(
            data_dir / "products.csv", ["product_code", "line_of_business"], [list(r[:2]) for r in PRODUCTS]
        ),
        "brokers": _write(
            data_dir / "brokers.csv",
            ["broker_id", "name", "country_code"],
            [[f"BR{n:03d}", name, COUNTRIES[n % len(COUNTRIES)][0]] for n, name in enumerate(_BROKERS, start=1)],
        ),
    }
    for name, header in HEADERS.items():
        feed = getattr(book, "exposure" if name == "exposure_month" else name)
        counts[name] = _write(data_dir / f"{name}.csv", header, [row for day, row in feed if day <= as_of])
    return counts


def write_inbox(book: Book, inbox: Path, day: date) -> list[str]:
    """Write the files that land on ``day``. Some days a sender changes the layout."""
    stamp, index = day.strftime("%Y%m%d"), BATCH_DAYS.index(day)
    since = BATCH_DAYS[index - 1] if index else BATCH_DAYS[0] - timedelta(days=6)
    names = []
    header = HEADERS["premiums"]
    rows = [row for when, row in book.adjustments if when == day]
    if index == 1:  # an extra column: allowed, recorded as a warning
        header, rows = [*header, "channel"], [[*row, "broker"] for row in rows]
    elif index == 2:  # a letter O typed for a zero: the file is blocked
        rows = [list(row) for row in rows]
        rows[0][3] = rows[0][3].replace("0", "O", 1)
    elif index == 3:  # columns in another order: accepted
        order = [0, 1, 5, 2, 3, 4]
        header, rows = [header[i] for i in order], [[row[i] for i in order] for row in rows]
    _write(inbox / f"premiums_{stamp}.csv", header, rows)
    names.append(f"premiums_{stamp}.csv")
    events = [row for when, row in book.cdc if since < when <= day or (index == 0 and when <= day)]
    _write(
        inbox / f"claim_cdc_{stamp}.csv",
        ["event_id", "claim_id", "op", "seq", "status", "amount", "event_at"],
        events,
    )
    names.append(f"claim_cdc_{stamp}.csv")
    changes = [row for when, row in book.holder_changes if when == day]
    _write(
        inbox / f"policyholder_changes_{stamp}.csv",
        ["policyholder_id", "name", "country_code", "updated_at", "op"],
        changes,
    )
    names.append(f"policyholder_changes_{stamp}.csv")
    return names


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="folder to write the feeds into")
    args = parser.parse_args(argv)
    book = Book()
    counts = write_extracts(book, args.out / "data", VALUATION)
    for day in BATCH_DAYS:
        write_inbox(book, args.out / "inbox" / day.isoformat(), day)
    for name, count in counts.items():
        print(f"{name:18} {count:>7,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
