"""Apply a change-data-capture feed to a current-state table, safely and repeatably."""

from __future__ import annotations

import duckdb

from warehouse.sqlutil import ident


def apply_cdc(
    con: duckdb.DuckDBPyConnection,
    batch_id: str,
    *,
    source_table: str = "stg_claim_cdc",
    target: str = "fact_claim_current",
) -> dict[str, int]:
    """Apply events from ``source_table`` to ``target`` and return counts.

    Events have ``event_id``, ``claim_id``, ``op`` (``c``, ``u``, ``d``), ``seq``,
    ``status``, ``amount``, and ``event_at``. Rules:

    - An ``event_id`` already processed, or repeated in the batch, is a duplicate.
    - Events for one claim apply in ``seq`` order. An event whose ``seq`` is not above
      the claim's ``last_seq`` is stale and is ignored.
    - A delete marks the claim ``is_deleted`` and keeps its last status and amount.
      A later create or update with a higher ``seq`` reinstates it.
    - Every processed ``event_id`` that was not a duplicate is logged in ``batch_cdc_event``.
    """
    source, table = ident(source_table), ident(target)
    con.execute(
        f"CREATE TABLE IF NOT EXISTS {table} (claim_id VARCHAR PRIMARY KEY, status VARCHAR, amount DECIMAL(18,2), "
        "last_seq INTEGER, is_deleted BOOLEAN, batch_id VARCHAR)"
    )
    con.execute("CREATE TABLE IF NOT EXISTS batch_cdc_event (event_id VARCHAR PRIMARY KEY, batch_id VARCHAR)")
    events = con.execute(
        "SELECT event_id, claim_id, op, CAST(seq AS INTEGER), status, "
        "CAST(NULLIF(CAST(amount AS VARCHAR), '') AS DECIMAL(18,2)) "
        f"FROM {source} ORDER BY claim_id, CAST(seq AS INTEGER), rowid"
    ).fetchall()
    counts = {"applied": 0, "duplicates": 0, "stale": 0, "deleted": 0}
    seen = {row[0] for row in con.execute("SELECT event_id FROM batch_cdc_event").fetchall()}
    first_in_batch: set[str] = set()
    # An exact repeat inside the batch is a duplicate even when it sorts after its twin.
    for event_id, claim_id, op, seq, status, amount in events:
        if event_id in seen or event_id in first_in_batch:
            counts["duplicates"] += 1
            continue
        first_in_batch.add(event_id)
        current = con.execute(f"SELECT last_seq FROM {table} WHERE claim_id = ?", [claim_id]).fetchone()
        if current is not None and seq <= current[0]:
            counts["stale"] += 1
        elif op == "d":
            if current is None:
                con.execute(f"INSERT INTO {table} VALUES (?, NULL, NULL, ?, TRUE, ?)", [claim_id, seq, batch_id])
            else:
                con.execute(
                    f"UPDATE {table} SET is_deleted = TRUE, last_seq = ?, batch_id = ? WHERE claim_id = ?",
                    [seq, batch_id, claim_id],
                )
            counts["deleted"] += 1
        elif current is None:
            con.execute(f"INSERT INTO {table} VALUES (?, ?, ?, ?, FALSE, ?)", [claim_id, status, amount, seq, batch_id])
            counts["applied"] += 1
        else:
            con.execute(
                f"UPDATE {table} SET status = ?, amount = ?, last_seq = ?, is_deleted = FALSE, batch_id = ? "
                "WHERE claim_id = ?",
                [status, amount, seq, batch_id, claim_id],
            )
            counts["applied"] += 1
        con.execute("INSERT INTO batch_cdc_event VALUES (?, ?)", [event_id, batch_id])
    return counts
