"""Apply a change feed to an existing SCD2 dimension without rebuilding it."""

from __future__ import annotations

import duckdb

from warehouse.sqlutil import ident


def merge_scd2(
    con: duckdb.DuckDBPyConnection,
    *,
    dest: str,
    key: str,
    attrs: list[str],
    sk: str,
    changes: str,
    when: str = "updated_at",
) -> dict[str, int]:
    """Merge ``changes`` into the SCD2 table ``dest`` and return counts.

    Changes apply in ``when`` order. An upsert whose attributes match the current
    version is unchanged. A newer upsert closes the current version at ``when`` and
    inserts a new current one. A change at or before the current version's start is
    stale and is not applied. A delete closes the current version and adds no row.
    Running the same feed twice changes nothing.
    """
    dest_name, key_name, sk_name, when_name = ident(dest), ident(key), ident(sk), ident(when)
    changes_name = ident(changes)
    attr_names = [ident(column) for column in attrs]
    attr_sql = ", ".join(attr_names)
    has_op = bool(
        con.execute(
            "SELECT COUNT(*) FROM information_schema.columns WHERE table_name = ? AND column_name = 'op'",
            [changes_name],
        ).fetchone()[0]  # type: ignore[index]
    )
    op_sql = "op" if has_op else "'upsert'"
    feed = con.execute(
        f"""
        SELECT {key_name}, {attr_sql}, CAST({when_name} AS TIMESTAMP) AS at, {op_sql} AS op
        FROM {changes_name}
        ORDER BY CAST({when_name} AS TIMESTAMP), rowid
        """
    ).fetchall()
    counts = {"inserted": 0, "closed": 0, "unchanged": 0, "stale": 0}
    next_sk = (con.execute(f"SELECT COALESCE(MAX({sk_name}), 0) FROM {dest_name}").fetchone() or (0,))[0]
    width = len(attr_names)
    for row in feed:
        business_key, values, at, op = row[0], tuple(row[1 : 1 + width]), row[1 + width], row[2 + width]
        current = con.execute(
            f"SELECT {sk_name}, {attr_sql}, effective_from FROM {dest_name} WHERE {key_name} = ? AND is_current",
            [business_key],
        ).fetchone()
        if op == "delete":
            if current is None:
                counts["unchanged"] += 1
            elif at <= current[1 + width]:
                counts["stale"] += 1
            else:
                _close(con, dest_name, sk_name, current[0], at)
                counts["closed"] += 1
            continue
        if current is None:
            last_end = con.execute(
                f"SELECT MAX(effective_to) FROM {dest_name} WHERE {key_name} = ?", [business_key]
            ).fetchone()[0]  # type: ignore[index]
            if last_end is not None and at < last_end:
                counts["stale"] += 1
                continue
        else:
            same = tuple(current[1 : 1 + width]) == values
            started = current[1 + width]
            if at < started or (at == started and not same):
                counts["stale"] += 1
                continue
            if same:
                counts["unchanged"] += 1
                continue
            _close(con, dest_name, sk_name, current[0], at)
            counts["closed"] += 1
        next_sk += 1
        placeholders = ", ".join("?" for _ in range(width))
        con.execute(
            f"INSERT INTO {dest_name} ({sk_name}, {key_name}, {attr_sql}, effective_from, effective_to, is_current) "
            f"VALUES (?, ?, {placeholders}, ?, NULL, TRUE)",
            [next_sk, business_key, *values, at],
        )
        counts["inserted"] += 1
    return counts


def _close(con: duckdb.DuckDBPyConnection, dest: str, sk: str, sk_value: int, at: object) -> None:
    con.execute(f"UPDATE {dest} SET effective_to = ?, is_current = FALSE WHERE {sk} = ?", [at, sk_value])
