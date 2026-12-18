"""Batch control: one row per step, with resume that skips succeeded steps."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import duckdb

StepHandler = Callable[[], None]


def ensure_control(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS batch_control (
            batch_id VARCHAR,
            source VARCHAR,
            step VARCHAR,
            watermark VARCHAR,
            status VARCHAR,
            started_at VARCHAR,
            finished_at VARCHAR
        )
        """
    )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def step_row(con: duckdb.DuckDBPyConnection, batch_id: str, step: str) -> tuple | None:
    ensure_control(con)
    return con.execute(
        """
        SELECT status, started_at, finished_at, watermark
        FROM batch_control
        WHERE batch_id = ? AND step = ?
        """,
        [batch_id, step],
    ).fetchone()


def _save(
    con: duckdb.DuckDBPyConnection,
    *,
    batch_id: str,
    source: str,
    step: str,
    watermark: str | None,
    status: str,
    started_at: str,
    finished_at: str | None,
) -> None:
    con.execute(
        "DELETE FROM batch_control WHERE batch_id = ? AND step = ?",
        [batch_id, step],
    )
    con.execute(
        "INSERT INTO batch_control VALUES (?, ?, ?, ?, ?, ?, ?)",
        [batch_id, source, step, watermark, status, started_at, finished_at],
    )


def run_steps(
    con: duckdb.DuckDBPyConnection,
    *,
    batch_id: str,
    source: str,
    steps: list[str],
    handlers: dict[str, StepHandler],
    watermark: str | None = None,
    fail_step: str | None = None,
) -> list[str]:
    """Run steps that are not already succeeded.

    A simulated or real failure marks that step failed and stops the batch.
    The next call with the same batch id resumes at the failed step.
    """
    ensure_control(con)
    ran: list[str] = []
    for step in steps:
        existing = step_row(con, batch_id, step)
        if existing and existing[0] == "succeeded":
            continue
        started = existing[1] if existing and existing[1] else _now()
        _save(
            con,
            batch_id=batch_id,
            source=source,
            step=step,
            watermark=watermark,
            status="running",
            started_at=started,
            finished_at=None,
        )
        try:
            if fail_step == step:
                raise RuntimeError(f"simulated failure at {step}")
            handlers[step]()
        except Exception:
            _save(
                con,
                batch_id=batch_id,
                source=source,
                step=step,
                watermark=watermark,
                status="failed",
                started_at=started,
                finished_at=_now(),
            )
            raise
        _save(
            con,
            batch_id=batch_id,
            source=source,
            step=step,
            watermark=watermark,
            status="succeeded",
            started_at=started,
            finished_at=_now(),
        )
        ran.append(step)
    return ran
