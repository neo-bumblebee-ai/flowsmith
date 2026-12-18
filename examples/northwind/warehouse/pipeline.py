"""One batch run: stage, conform, load, check, and publish feedback.

Steps are checkpointed. A failed batch resumes at the failed step and
fact loads upsert by business key, so a re-run does not duplicate rows.
"""

from __future__ import annotations

from pathlib import Path

from warehouse.batch import run_steps
from warehouse.corrections import apply_corrections
from warehouse.dims import build_dimensions
from warehouse.facts import load_claims, load_premiums
from warehouse.incremental import (
    advance_watermark,
    get_watermark,
    resolve_late_premiums,
)
from warehouse.quality import blocking_failures, load_rules, run_rules, write_dq_results
from warehouse.quarantine import (
    EmailNotifier,
    FileNotifier,
    Notifier,
    WebhookNotifier,
    open_rejects,
    publish_feedback,
)
from warehouse.snapshots import build_snapshots
from warehouse.sqlutil import connect
from warehouse.staging import stage_all, stage_file

FULL_STEPS = [
    "stage",
    "dimensions",
    "facts",
    "snapshots",
    "late_resolve",
    "quality",
    "feedback",
]


def run_batch(
    db_path: Path,
    data_dir: Path,
    batch_id: str,
    *,
    rules_path: Path,
    outbox: Path,
    strict_fk: bool = False,
    rebuild_dims: bool = True,
    incoming_premiums: Path | None = None,
    append_policies: Path | None = None,
    correction_file: Path | None = None,
    fail_step: str | None = None,
    as_of: str = "2024-12-31",
    steps: list[str] | None = None,
    notifiers: list[Notifier] | None = None,
) -> dict[str, object]:
    """Run a batch, or resume it when ``batch_id`` already has succeeded steps."""
    file_notifier = FileNotifier(outbox)
    email_notifier = EmailNotifier()
    webhook_notifier = WebhookNotifier()
    sinks: list[Notifier] = (
        notifiers
        if notifiers is not None
        else [
            file_notifier,
            email_notifier,
            webhook_notifier,
        ]
    )
    con = connect(db_path)
    try:
        selected = list(steps or FULL_STEPS)
        if correction_file is not None and "corrections" not in selected:
            selected = ["corrections", *selected]

        def stage() -> None:
            if append_policies is not None:
                stage_file(con, "policies", append_policies, mode="append")
                return
            if incoming_premiums is not None:
                stage_file(
                    con,
                    "premiums",
                    incoming_premiums,
                    staging_name="stg_incoming_premium",
                )
                return
            if correction_file is None:
                stage_all(con, data_dir)

        def dimensions() -> None:
            if rebuild_dims:
                build_dimensions(con)

        def facts() -> None:
            source = "stg_incoming_premium" if incoming_premiums is not None else "stg_premiums"
            # A newly delivered file is not filtered by the incremental watermark.
            watermark = None if incoming_premiums is not None else get_watermark(con, "premiums")
            stats = load_premiums(
                con,
                batch_id,
                source_table=source,
                strict_fk=strict_fk,
                watermark=watermark,
            )
            advance_watermark(con, "premiums", stats["max_posted_at"], batch_id)  # type: ignore[arg-type]
            if incoming_premiums is None and correction_file is None:
                load_claims(con, batch_id)

        def snapshots() -> None:
            if incoming_premiums is None and correction_file is None:
                build_snapshots(con, batch_id)

        def late_resolve() -> None:
            resolve_late_premiums(con, batch_id)

        def corrections() -> None:
            if correction_file is None:
                return
            apply_corrections(con, correction_file, batch_id)

        def quality() -> None:
            rules = load_rules(rules_path)
            results = run_rules(con, rules, as_of=as_of)
            write_dq_results(con, results, batch_id)
            blocked = blocking_failures(results)
            if blocked:
                names = ", ".join(item["rule_id"] for item in blocked)
                raise RuntimeError(f"blocking data-quality rules failed: {names}")

        def feedback() -> None:
            publish_feedback(con, batch_id=batch_id, source="premiums", notifiers=sinks)
            publish_feedback(con, batch_id=batch_id, source="exposure_month", notifiers=sinks)

        handlers = {
            "stage": stage,
            "dimensions": dimensions,
            "facts": facts,
            "snapshots": snapshots,
            "late_resolve": late_resolve,
            "corrections": corrections,
            "quality": quality,
            "feedback": feedback,
        }
        ran = run_steps(
            con,
            batch_id=batch_id,
            source="northwind",
            steps=selected,
            handlers=handlers,
            watermark=get_watermark(con, "premiums"),
            fail_step=fail_step,
        )
        premium_count = con.execute("SELECT COUNT(*) FROM fact_premium").fetchone()
        return {
            "batch_id": batch_id,
            "steps_ran": ran,
            "premium_rows": int(premium_count[0]) if premium_count else 0,
            "open_premium_rejects": len(open_rejects(con, batch_id=batch_id, source="premiums")),
            "file_paths": [str(path) for path in file_notifier.paths],
            "email_messages": len(email_notifier.sent),
            "webhook_messages": len(webhook_notifier.payloads),
        }
    finally:
        con.close()
