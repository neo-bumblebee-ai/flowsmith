"""Apply backdated changes to an SCD2 dimension, then point facts at the right version.

A backdated change says: from this time on, the key had these attributes, until the next
version that already exists. It can split a version, correct one, extend history backwards,
or fill a gap. Neighbouring versions that end up identical are merged into one.
"""

from __future__ import annotations

import duckdb

from warehouse.sqlutil import ident


def apply_backdated(
    con: duckdb.DuckDBPyConnection,
    *,
    dest: str,
    key: str,
    attrs: list[str],
    sk: str,
    changes: str,
    when: str = "effective_at",
) -> dict[str, int]:
    """Apply the change feed in ``changes`` to the SCD2 table ``dest``. Safe to run again."""
    dest_name, key_name, sk_name = ident(dest), ident(key), ident(sk)
    attr_names = [ident(column) for column in attrs]
    attr_sql = ", ".join(attr_names)
    width = len(attr_names)
    feed = con.execute(
        f"""
        SELECT {key_name}, {attr_sql}, CAST({ident(when)} AS TIMESTAMP) AS at
        FROM {ident(changes)}
        ORDER BY CAST({ident(when)} AS TIMESTAMP), rowid
        """
    ).fetchall()
    counts = {"inserted": 0, "corrected": 0, "merged": 0, "unchanged": 0, "superseded": 0}

    def versions(business_key: object) -> list[tuple]:
        return con.execute(
            f"SELECT {sk_name}, {attr_sql}, effective_from, effective_to FROM {dest_name} "
            f"WHERE {key_name} = ? ORDER BY effective_from",
            [business_key],
        ).fetchall()

    def insert(business_key: object, values: tuple, start: object, end: object) -> None:
        new_sk = con.execute(f"SELECT COALESCE(MAX({sk_name}), 0) + 1 FROM {dest_name}").fetchone()[0]  # type: ignore[index]
        marks = ", ".join("?" for _ in range(width))
        con.execute(
            f"INSERT INTO {dest_name} ({sk_name}, {key_name}, {attr_sql}, effective_from, effective_to, is_current) "
            f"VALUES (?, ?, {marks}, ?, ?, ?)",
            [new_sk, business_key, *values, start, end, end is None],
        )
        counts["inserted"] += 1

    def coalesce(business_key: object) -> None:
        while True:
            rows = versions(business_key)
            pair = next(
                (
                    (a, b)
                    for a, b in zip(rows, rows[1:], strict=False)
                    if a[2 + width] == b[1 + width] and a[1 : 1 + width] == b[1 : 1 + width]
                ),
                None,
            )
            if pair is None:
                return
            earlier, later = pair
            keep, drop = min(earlier[0], later[0]), max(earlier[0], later[0])
            con.execute(f"DELETE FROM {dest_name} WHERE {sk_name} = ?", [drop])
            con.execute(
                f"UPDATE {dest_name} SET effective_from = ?, effective_to = ?, is_current = ? WHERE {sk_name} = ?",
                [earlier[1 + width], later[2 + width], later[2 + width] is None, keep],
            )
            counts["merged"] += 1

    for index, row in enumerate(feed):
        business_key, values, at = row[0], tuple(row[1 : 1 + width]), row[1 + width]
        if any(later[0] == business_key and later[1 + width] == at for later in feed[index + 1 :]):
            counts["superseded"] += 1
            continue
        rows = versions(business_key)
        starting = next((v for v in rows if v[1 + width] == at), None)
        covering = next((v for v in rows if v[1 + width] < at and (v[2 + width] is None or at < v[2 + width])), None)
        if starting is not None:
            if tuple(starting[1 : 1 + width]) == values:
                counts["unchanged"] += 1
                continue
            sets = ", ".join(f"{name} = ?" for name in attr_names)
            con.execute(f"UPDATE {dest_name} SET {sets} WHERE {sk_name} = ?", [*values, starting[0]])
            counts["corrected"] += 1
        elif covering is not None:
            if tuple(covering[1 : 1 + width]) == values:
                counts["unchanged"] += 1
                continue
            con.execute(
                f"UPDATE {dest_name} SET effective_to = ?, is_current = FALSE WHERE {sk_name} = ?", [at, covering[0]]
            )
            insert(business_key, values, at, covering[2 + width])
        else:
            following = next((v for v in rows if v[1 + width] > at), None)
            insert(business_key, values, at, None if following is None else following[1 + width])
        coalesce(business_key)
    return counts


def rekey_facts(
    con: duckdb.DuckDBPyConnection,
    *,
    fact: str,
    fact_key: str,
    fact_date: str,
    fact_sk: str,
    dim: str,
    dim_key: str,
    dim_sk: str,
) -> int:
    """Point every fact row at the version in effect on its date. Return how many rows changed."""
    fact_name, sk_name = ident(fact), ident(fact_sk)
    lookup = f"""
        SELECT d.{ident(dim_sk)}
        FROM {ident(dim)} AS d
        WHERE d.{ident(dim_key)} = f.{ident(fact_key)}
          AND d.effective_from <= CAST(f.{ident(fact_date)} AS TIMESTAMP)
          AND (d.effective_to IS NULL OR CAST(f.{ident(fact_date)} AS TIMESTAMP) < d.effective_to)
    """
    changed = con.execute(
        f"SELECT COUNT(*) FROM {fact_name} AS f WHERE f.{sk_name} IS DISTINCT FROM ({lookup})"
    ).fetchone()[0]  # type: ignore[index]
    con.execute(f"UPDATE {fact_name} AS f SET {sk_name} = ({lookup})")
    return int(changed)
