"""The one-time history load, with a switch between two ways of loading the facts.

``mode="row"`` is the reference path: ``warehouse.pipeline.run_batch``, one row at a time.
``mode="bulk"`` runs the same steps under the same checkpoints, with set-based loaders for the
four large feeds. Both leave the same tables behind, and a test holds them to that.

    python -m initial_load --mode bulk --db runs/northwind.duckdb
    python -m initial_load --mode row --demo      # a fresh warehouse in a temp dir

After it, ``warehouse.daily`` carries on with the same batch id: the steps already done are
skipped and the inbox files for the day are applied.
"""

from __future__ import annotations

import time
from pathlib import Path

from warehouse.batch import run_steps
from warehouse.dims import build_dimensions
from warehouse.incremental import advance_watermark, get_watermark, resolve_late_premiums
from warehouse.pipeline import FULL_STEPS, run_batch
from warehouse.quality import blocking_failures, load_rules, run_rules, write_dq_results
from warehouse.quarantine import FileNotifier, Notifier, open_rejects, publish_feedback
from warehouse.snapshots import build_claim_lifecycle, build_loss_ratio, build_policy_exposure
from warehouse.sqlutil import connect
from warehouse.staging import stage_all

from initial_load import bulk

MODES = ("row", "bulk")


def initial_load(
    db_path: Path,
    data_dir: Path,
    batch_id: str,
    *,
    mode: str = "row",
    rules_path: Path,
    outbox: Path,
    as_of: str = "2024-12-31",
    notifiers: list[Notifier] | None = None,
) -> dict[str, object]:
    """Load the full extracts in ``data_dir`` into a warehouse, row by row or in bulk."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}, not {mode!r}")
    started = time.perf_counter()
    if mode == "row":
        result = run_batch(
            db_path, data_dir, batch_id, rules_path=rules_path, outbox=outbox, as_of=as_of, notifiers=notifiers
        )
        return {**result, "mode": mode, "seconds": round(time.perf_counter() - started, 3)}

    sinks: list[Notifier] = notifiers if notifiers is not None else [FileNotifier(outbox)]
    con = connect(db_path)
    try:

        def facts() -> None:
            stats = bulk.load_premiums(con, batch_id, watermark=get_watermark(con, "premiums"))
            advance_watermark(con, "premiums", stats["max_posted_at"], batch_id)  # type: ignore[arg-type]
            bulk.load_claims(con, batch_id)

        def snapshots() -> None:
            bulk.load_credit_decisions(con, batch_id)
            bulk.load_credit_exposure(con, batch_id)
            build_policy_exposure(con, batch_id)
            build_claim_lifecycle(con, batch_id)
            build_loss_ratio(con, batch_id)

        def quality() -> None:
            results = run_rules(con, load_rules(rules_path), as_of=as_of)
            write_dq_results(con, results, batch_id)
            blocked = blocking_failures(results)
            if blocked:
                names = ", ".join(item["rule_id"] for item in blocked)
                raise RuntimeError(f"blocking data-quality rules failed: {names}")

        def feedback() -> None:
            publish_feedback(con, batch_id=batch_id, source="premiums", notifiers=sinks)
            publish_feedback(con, batch_id=batch_id, source="exposure_month", notifiers=sinks)

        handlers = {
            "stage": lambda: stage_all(con, data_dir),
            "dimensions": lambda: build_dimensions(con),
            "facts": facts,
            "snapshots": snapshots,
            "late_resolve": lambda: resolve_late_premiums(con, batch_id),
            "quality": quality,
            "feedback": feedback,
        }
        ran = run_steps(
            con,
            batch_id=batch_id,
            source="northwind",
            steps=list(FULL_STEPS),
            handlers=handlers,
            watermark=get_watermark(con, "premiums"),
        )
        premium_rows = con.execute("SELECT COUNT(*) FROM fact_premium").fetchone()[0]
        return {
            "batch_id": batch_id,
            "steps_ran": ran,
            "premium_rows": int(premium_rows),
            "open_premium_rejects": len(open_rejects(con, batch_id=batch_id, source="premiums")),
            "mode": mode,
            "seconds": round(time.perf_counter() - started, 3),
        }
    finally:
        con.close()
