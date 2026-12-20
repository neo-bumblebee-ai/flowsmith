"""Bundled spec scenarios. The mock provider replays these files."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    summary: str
    skills: tuple[str, ...]
    files: tuple[str, ...]
    tests: tuple[str, ...]
    sample_sql: str
    acceptance: tuple[str, ...]
    buggy_file: str | None = None
    buggy_replace: tuple[str, str] | None = None


SCENARIOS: dict[str, Scenario] = {
    item.id: item
    for item in (
        Scenario(
            id="staging_ingest",
            title="Stage Northwind extracts with schema checks",
            summary="Load synthetic source files into staging tables and reject a missing column.",
            skills=("python-pipeline", "pytest-writer"),
            files=("warehouse/sqlutil.py", "warehouse/staging.py"),
            tests=("tests/conftest.py", "tests/test_staging.py"),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/policyholders.csv')",
            acceptance=(
                "Every known CSV lands in a stg_ table.",
                "A file missing a required column raises ValueError.",
            ),
        ),
        Scenario(
            id="conformed_dimensions",
            title="Conformed dimensions, including SCD2 parties and credit limits",
            summary=(
                "Build date, country, currency, product, broker, and SCD2 "
                "policyholder, buyer, policy, and credit-limit dimensions."
            ),
            skills=("sql-quality", "pytest-writer"),
            files=("warehouse/dims.py",),
            tests=("tests/test_dims.py",),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/buyers.csv')",
            acceptance=(
                "SCD2 versions meet at boundaries and do not overlap.",
                "A February premium sees the policyholder country that was current then.",
            ),
        ),
        Scenario(
            id="facts_and_late_arrivals",
            title="Premium and claim facts, watermarks, and late policies",
            summary=(
                "Load transactional facts with surrogate lookups. Park unknown "
                "policies, resolve them once, and keep the watermark exclusive."
            ),
            skills=("sql-quality", "python-pipeline", "pytest-writer"),
            files=("warehouse/quarantine.py", "warehouse/incremental.py", "warehouse/facts.py"),
            tests=("tests/test_facts.py", "tests/test_incremental.py"),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/premiums.csv')",
            acceptance=(
                "Premium rows point at the policy and policyholder version effective on posted_at.",
                "A watermark equal to a posted_at does not reload that row.",
                "POL004 arrives later and PRM008 loads once.",
            ),
            buggy_file="warehouse/incremental.py",
            buggy_replace=('WATERMARK_OP = ">"', 'WATERMARK_OP = ">="'),
        ),
        Scenario(
            id="credit_and_snapshots",
            title="Credit decisions and snapshot facts",
            summary=(
                "Build credit decisions, monthly exposure, policy exposure, "
                "the claims lifecycle, and a loss-ratio mart."
            ),
            skills=("sql-quality", "pytest-writer"),
            files=("warehouse/snapshots.py",),
            tests=("tests/test_snapshots.py",),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/exposure_month.csv')",
            acceptance=(
                "Exposure over the approved limit without a flag is quarantined.",
                "Claim CLM001 is an accumulating snapshot with status closed.",
            ),
        ),
        Scenario(
            id="data_quality",
            title="Declarative data-quality rules",
            summary=(
                "Evaluate YAML rules for grain, keys, ranges, freshness, SCD2 overlap, and exposure versus limit."
            ),
            skills=("sql-quality", "pytest-writer"),
            files=("warehouse/quality.py", "dq/rules.yaml"),
            tests=("tests/test_quality.py",),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/claims.csv')",
            acceptance=(
                "A clean warehouse has no blocking rule failures.",
                "Overlapping SCD2 ranges and unflagged over-limit exposure fail closed.",
            ),
        ),
        Scenario(
            id="operate_and_correct",
            title="Restartable batches, feedback files, and corrections",
            summary=(
                "Checkpoint each step, quarantine bad premiums, write an outbox "
                "file, and reload corrections without duplicating facts."
            ),
            skills=("python-pipeline", "sql-quality", "pytest-writer"),
            files=("warehouse/batch.py", "warehouse/corrections.py", "warehouse/pipeline.py"),
            tests=("tests/test_e2e.py",),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/corrections.csv')",
            acceptance=(
                "A failed facts step resumes without rerunning dimensions.",
                "Corrected premiums replace open rejects and leave an audit row.",
            ),
        ),
        Scenario(
            id="streaming_serving",
            title="In-memory stream, dead letters, and serving aggregates",
            summary=(
                "Publish synthetic events, apply the same row rules, quarantine "
                "a bad exposure, and restart from a checkpoint."
            ),
            skills=("python-pipeline", "pytest-writer"),
            files=(
                "warehouse/streaming.py",
                "warehouse/kafka_io.py",
                "warehouse/serving_postgres.py",
            ),
            tests=("tests/test_streaming.py",),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/credit_decisions.csv')",
            acceptance=(
                "A second consume from the checkpoint does not double counts.",
                "The over-limit event is on the dead-letter topic and in error_reject.",
            ),
        ),
        Scenario(
            id="scd2_merge",
            title="Incremental SCD2 merge from a change feed",
            summary="Apply upserts and deletes to an SCD2 dimension without a rebuild, and ignore stale changes.",
            skills=("sql-quality", "python-pipeline", "pytest-writer"),
            files=("warehouse/scd2_merge.py",),
            tests=("tests/test_scd2_merge.py",),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/policyholder_changes.csv')",
            acceptance=(
                "A newer upsert closes the current version and inserts a new one.",
                "Running the same feed twice inserts and closes nothing the second time.",
            ),
        ),
        Scenario(
            id="schema_drift",
            title="Detect and handle schema drift in an extract",
            summary="Detect added, missing, reordered, and mistyped columns, then accept, warn, or block the load.",
            skills=("python-pipeline", "pytest-writer"),
            files=("warehouse/schema_drift.py",),
            tests=("tests/test_schema_drift.py",),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/premiums_drift_added.csv')",
            acceptance=(
                "A missing required column or an uncastable value blocks the load and leaves the table untouched.",
                "Every attempt, including a blocked one, is logged.",
            ),
        ),
        Scenario(
            id="cdc_dedupe",
            title="Apply a CDC feed with duplicates, out-of-order events, and deletes",
            summary="Keep a current-state table correct when events repeat, arrive late, or delete records.",
            skills=("sql-quality", "python-pipeline", "pytest-writer"),
            files=("warehouse/cdc.py",),
            tests=("tests/test_cdc.py",),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/claim_cdc_1.csv')",
            acceptance=(
                "A replayed or stale event changes nothing.",
                "A higher-seq update reinstates a deleted claim.",
            ),
        ),
        Scenario(
            id="daily_load",
            title="One automated daily load across batch, SCD2 merge, CDC, and drift-gated premiums",
            summary="Run the core batch, then apply an inbox of change feeds, CDC files, and new premium files.",
            skills=("python-pipeline", "pytest-writer"),
            files=("warehouse/daily.py",),
            tests=("tests/test_daily.py",),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/policyholder_changes.csv')",
            acceptance=(
                "Later runs keep merged dimension history instead of rebuilding it.",
                "A blocked premium file is set aside and the rest of the load still runs.",
                "Handled files leave the inbox, and replaying them changes nothing.",
            ),
        ),
        Scenario(
            id="reporting",
            title="Reporting marts and one export on top of the facts and dimensions",
            summary="Build four report-ready marts and export them as plain rows for a dashboard.",
            skills=("python-pipeline", "pytest-writer"),
            files=("warehouse/reporting.py",),
            tests=("tests/test_reporting.py",),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/premiums.csv')",
            acceptance=(
                "A refresh rebuilds every mart and a second refresh gives the same rows.",
                "Amounts are never added across currencies.",
                "Load health counts every batch, even before an audit table exists.",
            ),
        ),
        Scenario(
            id="earned_premium",
            title="Earn premium day by day across endorsements and cancellations",
            summary="Hard tier. Turn premium transactions into layers, earn them by day, and report unearned premium.",
            skills=("python-pipeline", "sql-quality", "pytest-writer"),
            files=("warehouse/earning.py",),
            tests=("tests/test_earning.py", "tests/test_earning_fuzz.py"),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/premium_txn.csv')",
            acceptance=(
                "Monthly earned amounts add up to the layer's earned amount to the cent.",
                "A cancellation stops earning and books the return premium.",
                "Bad transactions are rejected with one reason each and never earn.",
            ),
        ),
        Scenario(
            id="scd2_backdated",
            title="Apply backdated changes to SCD2 history and re-point the facts",
            summary="Hard tier. Rewrite dimension history in the middle, merge equal neighbours, and re-key facts.",
            skills=("sql-quality", "python-pipeline", "pytest-writer"),
            files=("warehouse/scd2_backdated.py",),
            tests=("tests/test_scd2_backdated.py", "tests/test_scd2_backdated_fuzz.py"),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/policyholder_backdated.csv')",
            acceptance=(
                "Versions of a key never overlap and exactly one open version is current.",
                "Running the same feed twice changes nothing the second time.",
                "Every fact row points at the version that covers its date, or at null.",
            ),
        ),
        Scenario(
            id="loss_triangle",
            title="Build a paid-loss triangle and project ultimate losses",
            summary="Hard tier. Build a dense paid-loss triangle, age-to-age factors, and projected ultimates.",
            skills=("python-pipeline", "sql-quality", "pytest-writer"),
            files=("warehouse/triangle.py",),
            tests=("tests/test_triangle.py", "tests/test_triangle_fuzz.py"),
            sample_sql="SELECT count(*) AS n FROM read_csv_auto('data/triangle_claims.csv')",
            acceptance=(
                "The triangle has a cell for every origin and development month up to the valuation date.",
                "Factors and ultimates use exact decimals rounded half away from zero.",
                "A rebuild for another valuation date leaves no rows from the earlier one.",
            ),
        ),
    )
}


def generated_paths() -> set[str]:
    paths: set[str] = set()
    for scenario in SCENARIOS.values():
        paths.update(scenario.files)
        paths.update(scenario.tests)
    return paths


def read_scenario_files(root: Path, scenario: Scenario, iteration: int) -> list[tuple[str, str]]:
    """Return (relative path, text) for the coder role."""
    files: list[tuple[str, str]] = []
    for relative in scenario.files:
        text = (root / relative).read_text(encoding="utf-8")
        if iteration == 1 and scenario.buggy_file == relative and scenario.buggy_replace is not None:
            old, new = scenario.buggy_replace
            if old not in text:
                raise RuntimeError(f"{relative} has no buggy_replace target")
            text = text.replace(old, new, 1)
        files.append((relative, text))
    return files
