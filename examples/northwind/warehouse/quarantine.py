"""Reject rows, an outbox feedback file, and notifiers that do not send anything."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import duckdb


@dataclass
class Reject:
    record_key: str
    rule_id: str
    reason: str
    source: str
    batch_id: str
    payload: dict[str, str] | None = None


@dataclass
class Notification:
    batch_id: str
    source: str
    rejects: list[Reject]


class Notifier(Protocol):
    """Pluggable sink. Implementations in this package never open a socket."""

    def notify(self, message: Notification) -> str: ...


def ensure_rejects(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS error_reject (
            batch_id VARCHAR,
            source VARCHAR,
            rule_id VARCHAR,
            reason VARCHAR,
            record_key VARCHAR,
            payload VARCHAR,
            status VARCHAR,
            resolution_batch_id VARCHAR
        )
        """
    )


def quarantine(
    con: duckdb.DuckDBPyConnection,
    reject: Reject,
) -> None:
    """Record one failed source row. Open rejects are replaced for the same key."""
    ensure_rejects(con)
    con.execute(
        """
        DELETE FROM error_reject
        WHERE record_key = ? AND source = ? AND status = 'open'
        """,
        [reject.record_key, reject.source],
    )
    con.execute(
        """
        INSERT INTO error_reject VALUES (?, ?, ?, ?, ?, ?, 'open', NULL)
        """,
        [
            reject.batch_id,
            reject.source,
            reject.rule_id,
            reject.reason,
            reject.record_key,
            json.dumps(reject.payload or {}),
        ],
    )


def open_rejects(
    con: duckdb.DuckDBPyConnection,
    *,
    batch_id: str | None = None,
    source: str | None = None,
) -> list[Reject]:
    ensure_rejects(con)
    sql = "SELECT batch_id, source, rule_id, reason, record_key, payload FROM error_reject WHERE status = 'open'"
    params: list[str] = []
    if batch_id is not None:
        sql += " AND batch_id = ?"
        params.append(batch_id)
    if source is not None:
        sql += " AND source = ?"
        params.append(source)
    rows = con.execute(sql, params).fetchall()
    found: list[Reject] = []
    for batch, src, rule_id, reason, record_key, payload in rows:
        found.append(
            Reject(
                record_key=record_key,
                rule_id=rule_id,
                reason=reason,
                source=src,
                batch_id=batch,
                payload=json.loads(payload) if payload else None,
            )
        )
    return found


def mark_resolved(
    con: duckdb.DuckDBPyConnection,
    record_key: str,
    resolution_batch_id: str,
) -> None:
    ensure_rejects(con)
    con.execute(
        """
        UPDATE error_reject
        SET status = 'resolved', resolution_batch_id = ?
        WHERE record_key = ? AND status = 'open'
        """,
        [resolution_batch_id, record_key],
    )


class FileNotifier:
    """Write JSON and CSV feedback into an outbox folder. This is the real sink."""

    def __init__(self, outbox: Path) -> None:
        self.outbox = outbox
        self.paths: list[Path] = []

    def notify(self, message: Notification) -> str:
        folder = self.outbox / message.source
        folder.mkdir(parents=True, exist_ok=True)
        json_path = folder / f"{message.batch_id}.json"
        csv_path = folder / f"{message.batch_id}.csv"
        body = {
            "batch_id": message.batch_id,
            "source": message.source,
            "rejects": [
                {
                    "record_key": item.record_key,
                    "rule_id": item.rule_id,
                    "reason": item.reason,
                }
                for item in message.rejects
            ],
        }
        json_path.write_text(json.dumps(body, indent=2), encoding="utf-8")
        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["record_key", "rule_id", "reason"])
            writer.writeheader()
            for item in message.rejects:
                writer.writerow(
                    {
                        "record_key": item.record_key,
                        "rule_id": item.rule_id,
                        "reason": item.reason,
                    }
                )
        self.paths.extend([json_path, csv_path])
        return str(json_path)


@dataclass
class EmailNotifier:
    """Record the message and return a stub id. Does not send mail."""

    sent: list[Notification] = field(default_factory=list)

    def notify(self, message: Notification) -> str:
        self.sent.append(message)
        return "email-stub:not-sent"


@dataclass
class WebhookNotifier:
    """Record the payload and return a stub id. Does not call a URL."""

    payloads: list[dict[str, object]] = field(default_factory=list)

    def notify(self, message: Notification) -> str:
        self.payloads.append(
            {
                "batch_id": message.batch_id,
                "source": message.source,
                "rejects": [item.record_key for item in message.rejects],
            }
        )
        return "webhook-stub:not-sent"


def publish_feedback(
    con: duckdb.DuckDBPyConnection,
    *,
    batch_id: str,
    source: str,
    notifiers: list[Notifier],
) -> list[str]:
    rejects = open_rejects(con, batch_id=batch_id, source=source)
    message = Notification(batch_id=batch_id, source=source, rejects=rejects)
    return [notifier.notify(message) for notifier in notifiers]
