from __future__ import annotations

import socket
from pathlib import Path

import pytest
from warehouse.batch import step_row
from warehouse.pipeline import run_batch
from warehouse.quarantine import EmailNotifier, Notification, Reject, WebhookNotifier
from warehouse.sqlutil import connect


def test_notifiers_do_not_open_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("socket opened")

    monkeypatch.setattr(socket, "socket", boom)
    message = Notification(
        batch_id="batch-1",
        source="premiums",
        rejects=[Reject("PRM1", "rule", "reason", "premiums", "batch-1")],
    )
    assert EmailNotifier().notify(message) == "email-stub:not-sent"
    assert WebhookNotifier().notify(message) == "webhook-stub:not-sent"


def test_bad_batch_feedback_correction_and_resume(tmp_path: Path, data_dir: Path, rules_path: Path) -> None:
    db = tmp_path / "warehouse.duckdb"
    outbox = tmp_path / "outbox"
    first = run_batch(db, data_dir, "batch-1", rules_path=rules_path, outbox=outbox)
    assert first["premium_rows"] == 4

    con = connect(db)
    late = con.execute("SELECT status FROM late_arriving WHERE record_key = 'PRM008'").fetchone()
    assert late == ("open",)
    con.close()

    resume_db = tmp_path / "resume.duckdb"
    with pytest.raises(RuntimeError, match="simulated failure at facts"):
        run_batch(
            resume_db,
            data_dir,
            "batch-1",
            rules_path=rules_path,
            outbox=tmp_path / "outbox-resume",
            fail_step="facts",
        )
    con = connect(resume_db)
    finished = step_row(con, "batch-1", "dimensions")
    assert finished is not None and finished[0] == "succeeded"
    finished_at = finished[2]
    con.close()
    resumed = run_batch(resume_db, data_dir, "batch-1", rules_path=rules_path, outbox=tmp_path / "outbox-resume")
    assert resumed["premium_rows"] == 4
    con = connect(resume_db)
    finished_again = step_row(con, "batch-1", "dimensions")
    assert finished_again is not None and finished_again[2] == finished_at
    con.close()

    bad = run_batch(
        db,
        data_dir,
        "batch-bad",
        rules_path=rules_path,
        outbox=outbox,
        incoming_premiums=data_dir / "premiums_bad.csv",
        strict_fk=True,
        rebuild_dims=False,
    )
    assert bad["premium_rows"] == 5
    feedback = Path(str(bad["file_paths"][0]))
    text = feedback.read_text(encoding="utf-8")
    assert "PRM005" in text
    assert "PRM006" in text
    assert feedback.with_suffix(".csv").exists()
    assert bad["email_messages"] >= 1
    assert bad["webhook_messages"] >= 1

    fixed = run_batch(
        db,
        data_dir,
        "batch-fix",
        rules_path=rules_path,
        outbox=outbox,
        correction_file=data_dir / "corrections.csv",
        rebuild_dims=False,
        steps=["corrections", "quality", "feedback"],
    )
    assert fixed["premium_rows"] == 7
    con = connect(db)
    open_bad = con.execute(
        """
        SELECT COUNT(*) FROM error_reject
        WHERE record_key IN ('PRM005', 'PRM006') AND status = 'open'
        """
    ).fetchone()
    resolved = con.execute(
        """
        SELECT COUNT(*) FROM error_reject
        WHERE record_key IN ('PRM005', 'PRM006')
          AND status = 'resolved'
          AND resolution_batch_id = 'batch-fix'
        """
    ).fetchone()
    audit = con.execute("SELECT COUNT(*) FROM correction_audit WHERE outcome = 'loaded'").fetchone()
    amount = con.execute("SELECT written_amount FROM fact_premium WHERE premium_id = 'PRM006'").fetchone()
    assert open_bad == (0,)
    assert resolved == (2,)
    assert audit == (2,)
    assert amount == (50.0,)
    con.close()

    run_batch(
        db,
        data_dir,
        "batch-late",
        rules_path=rules_path,
        outbox=outbox,
        append_policies=data_dir / "policies_late.csv",
        steps=["stage", "dimensions", "late_resolve"],
    )
    con = connect(db)
    once = con.execute("SELECT COUNT(*) FROM fact_premium WHERE premium_id = 'PRM008'").fetchone()
    con.close()
    run_batch(
        db,
        data_dir,
        "batch-late-again",
        rules_path=rules_path,
        outbox=outbox,
        steps=["late_resolve"],
    )
    con = connect(db)
    twice = con.execute("SELECT COUNT(*) FROM fact_premium WHERE premium_id = 'PRM008'").fetchone()
    assert once == (1,)
    assert twice == (1,)
    con.close()
