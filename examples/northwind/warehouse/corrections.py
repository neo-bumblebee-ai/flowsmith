"""Reprocess source corrections for rows that were quarantined."""

from __future__ import annotations

import csv
from pathlib import Path

import duckdb

from warehouse.dims import lookup_as_of
from warehouse.facts import insert_premium
from warehouse.quarantine import Reject, mark_resolved, quarantine


def ensure_audit(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS correction_audit (
            record_key VARCHAR,
            original_batch_id VARCHAR,
            resolution_batch_id VARCHAR,
            outcome VARCHAR,
            detail VARCHAR
        )
        """
    )


def apply_corrections(
    con: duckdb.DuckDBPyConnection,
    correction_file: Path,
    resolution_batch_id: str,
) -> dict[str, int]:
    """Match correction rows to open rejects, re-validate, and keep an audit trail.

    A corrected premium is loaded only when the policy version exists and the
    amounts are non-negative. Otherwise the reject stays open and a new audit
    row records ``still_invalid``.
    """
    ensure_audit(con)
    loaded = still_invalid = 0
    with correction_file.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            record_key = row["record_key"]
            original_batch = row["original_batch_id"]
            posted = row["posted_at"]
            written = float(row["written_amount"])
            earned = float(row["earned_amount"])
            payload = {
                "premium_id": row["premium_id"],
                "policy_id": row["policy_id"],
                "posted_at": posted,
                "written_amount": written,
                "earned_amount": earned,
                "currency_code": row["currency_code"],
            }
            if written < 0 or earned < 0:
                detail = "corrected amounts are still negative"
                outcome = "still_invalid"
                still_invalid += 1
                quarantine(
                    con,
                    Reject(
                        record_key=record_key,
                        rule_id="premium_amount_non_negative",
                        reason=detail,
                        source="premiums",
                        batch_id=resolution_batch_id,
                        payload={key: str(value) for key, value in payload.items()},
                    ),
                )
            else:
                found = lookup_as_of(
                    con,
                    "dim_policy",
                    "policy_id",
                    row["policy_id"],
                    posted,
                    ["policy_sk", "policyholder_id", "product_code", "broker_id"],
                )
                if found is None:
                    detail = f"policy_id {row['policy_id']} is still unknown"
                    outcome = "still_invalid"
                    still_invalid += 1
                else:
                    insert_premium(con, payload, found, resolution_batch_id)
                    mark_resolved(con, record_key, resolution_batch_id)
                    detail = "loaded into fact_premium"
                    outcome = "loaded"
                    loaded += 1
            con.execute(
                "INSERT INTO correction_audit VALUES (?, ?, ?, ?, ?)",
                [record_key, original_batch, resolution_batch_id, outcome, detail],
            )
    return {"loaded": loaded, "still_invalid": still_invalid}
