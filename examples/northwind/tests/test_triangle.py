from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

from warehouse.sqlutil import connect
from warehouse.triangle import build_triangle


def _loaded(tmp_path: Path, data_dir: Path):
    con = connect(tmp_path / "triangle.duckdb")
    con.execute(
        f"CREATE TABLE fact_claim AS SELECT * FROM read_csv_auto('{data_dir / 'triangle_claims.csv'}', header=true)"
    )
    return con


def _triangle(con) -> list[tuple]:
    return con.execute(
        "SELECT CAST(origin_month AS VARCHAR), dev_month, incremental_paid, cumulative_paid, paid_claims "
        "FROM mart_loss_triangle ORDER BY origin_month, dev_month"
    ).fetchall()


def _development(con) -> list[tuple]:
    return con.execute(
        "SELECT dev_month, origins, from_paid, to_paid, factor FROM mart_loss_development ORDER BY dev_month"
    ).fetchall()


def _ultimate(con) -> list[tuple]:
    return con.execute(
        "SELECT CAST(origin_month AS VARCHAR), latest_dev, paid_to_date, cdf, ultimate, ibnr "
        "FROM mart_loss_ultimate ORDER BY origin_month"
    ).fetchall()


def test_sample_triangle_is_dense_and_cumulative(tmp_path: Path, data_dir: Path) -> None:
    con = _loaded(tmp_path, data_dir)
    assert build_triangle(con, "2024-06-30") == {"claims": 7, "skipped": 1, "cells": 21, "factors": 5}
    assert _triangle(con) == [
        ("2024-01-01", 0, D("100.00"), D("100.00"), 1),
        ("2024-01-01", 1, D("200.00"), D("300.00"), 2),
        ("2024-01-01", 2, D("50.00"), D("350.00"), 2),
        ("2024-01-01", 3, D("-30.00"), D("320.00"), 2),
        ("2024-01-01", 4, D("0.00"), D("320.00"), 2),
        ("2024-01-01", 5, D("25.00"), D("345.00"), 2),
        ("2024-02-01", 0, D("80.00"), D("80.00"), 1),
        ("2024-02-01", 1, D("40.00"), D("120.00"), 1),
        ("2024-02-01", 2, D("0.00"), D("120.00"), 1),
        ("2024-02-01", 3, D("20.00"), D("140.00"), 1),
        ("2024-02-01", 4, D("0.00"), D("140.00"), 1),
        ("2024-03-01", 0, D("0.00"), D("0.00"), 0),
        ("2024-03-01", 1, D("0.00"), D("0.00"), 0),
        ("2024-03-01", 2, D("0.00"), D("0.00"), 0),
        ("2024-03-01", 3, D("0.00"), D("0.00"), 0),
        ("2024-04-01", 0, D("60.00"), D("60.00"), 1),
        ("2024-04-01", 1, D("90.00"), D("150.00"), 1),
        ("2024-04-01", 2, D("0.00"), D("150.00"), 1),
        ("2024-05-01", 0, D("0.00"), D("0.00"), 0),
        ("2024-05-01", 1, D("0.00"), D("0.00"), 0),
        # C7 was paid in May and reported in June: the payment sits at development month 0.
        ("2024-06-01", 0, D("10.00"), D("10.00"), 1),
    ]
    con.close()


def test_sample_factors_and_ultimates(tmp_path: Path, data_dir: Path) -> None:
    con = _loaded(tmp_path, data_dir)
    build_triangle(con, "2024-06-30")
    assert _development(con) == [
        (0, 5, D("240.00"), D("570.00"), D("2.3750")),
        (1, 4, D("570.00"), D("620.00"), D("1.0877")),
        (2, 3, D("470.00"), D("460.00"), D("0.9787")),
        (3, 2, D("460.00"), D("460.00"), D("1.0000")),
        (4, 1, D("320.00"), D("345.00"), D("1.0781")),
    ]
    assert _ultimate(con) == [
        ("2024-01-01", 5, D("345.00"), D("1.0000"), D("345.00"), D("0.00")),
        ("2024-02-01", 4, D("140.00"), D("1.0781"), D("150.93"), D("10.93")),
        ("2024-03-01", 3, D("0.00"), D("1.0781"), D("0.00"), D("0.00")),
        # 150 x 1.0551 is 158.265 exactly; half a cent rounds away from zero.
        ("2024-04-01", 2, D("150.00"), D("1.0551"), D("158.27"), D("8.27")),
        ("2024-05-01", 1, D("0.00"), D("1.1477"), D("0.00"), D("0.00")),
        ("2024-06-01", 0, D("10.00"), D("2.7257"), D("27.26"), D("17.26")),
    ]
    con.close()


def test_a_later_valuation_date_rebuilds_everything(tmp_path: Path, data_dir: Path) -> None:
    con = _loaded(tmp_path, data_dir)
    build_triangle(con, "2024-06-30")
    assert build_triangle(con, "2024-07-31") == {"claims": 8, "skipped": 1, "cells": 28, "factors": 6}
    cells = {(row[0], row[1]): row[2:] for row in _triangle(con)}
    assert len(cells) == 28
    assert cells[("2024-02-01", 5)] == (D("999.00"), D("1139.00"), 2)
    assert cells[("2024-07-01", 0)] == (D("45.00"), D("45.00"), 1)
    assert cells[("2024-06-01", 1)] == (D("0.00"), D("10.00"), 1)
    assert _development(con) == [
        (0, 6, D("250.00"), D("580.00"), D("2.3200")),
        (1, 5, D("570.00"), D("620.00"), D("1.0877")),
        (2, 4, D("620.00"), D("610.00"), D("0.9839")),
        (3, 3, D("460.00"), D("460.00"), D("1.0000")),
        (4, 2, D("460.00"), D("1484.00"), D("3.2261")),
        (5, 1, D("345.00"), D("345.00"), D("1.0000")),
    ]
    assert _ultimate(con) == [
        ("2024-01-01", 6, D("345.00"), D("1.0000"), D("345.00"), D("0.00")),
        ("2024-02-01", 5, D("1139.00"), D("1.0000"), D("1139.00"), D("0.00")),
        ("2024-03-01", 4, D("0.00"), D("3.2261"), D("0.00"), D("0.00")),
        ("2024-04-01", 3, D("150.00"), D("3.2261"), D("483.92"), D("333.92")),
        ("2024-05-01", 2, D("0.00"), D("3.1742"), D("0.00"), D("0.00")),
        ("2024-06-01", 1, D("10.00"), D("3.4525"), D("34.53"), D("24.53")),
        ("2024-07-01", 0, D("45.00"), D("8.0099"), D("360.45"), D("315.45")),
    ]
    # Going back to the earlier date gives the earlier answer: nothing is left over.
    assert build_triangle(con, "2024-06-30")["cells"] == 21
    assert len(_triangle(con)) == 21 and len(_development(con)) == 5 and len(_ultimate(con)) == 6
    con.close()


def test_zero_denominators_timestamps_and_a_named_source(tmp_path: Path) -> None:
    con = connect(tmp_path / "edges.duckdb")
    con.execute("CREATE TABLE stg_claim_moves (claim_id VARCHAR, txn_type VARCHAR, amount DOUBLE, txn_at TIMESTAMP)")
    con.execute(
        """
        INSERT INTO stg_claim_moves VALUES
        ('Z1', 'reported', 0, TIMESTAMP '2024-01-05 09:00:00'),
        ('Z2', 'reported', 0, TIMESTAMP '2024-02-01 00:00:00'),
        ('Z2', 'paid', 10, TIMESTAMP '2024-03-10 12:00:00'),
        ('Z3', 'reported', 0, TIMESTAMP '2024-03-31 23:30:00'),
        ('Z4', 'reserve', 75, TIMESTAMP '2024-02-15 08:00:00'),
        ('Z5', 'reported', 0, TIMESTAMP '2024-04-01 00:00:00')
        """
    )
    counts = build_triangle(con, "2024-03-31", source_table="stg_claim_moves")
    assert counts == {"claims": 3, "skipped": 1, "cells": 6, "factors": 2}
    assert _triangle(con) == [
        ("2024-01-01", 0, D("0.00"), D("0.00"), 0),
        ("2024-01-01", 1, D("0.00"), D("0.00"), 0),
        ("2024-01-01", 2, D("0.00"), D("0.00"), 0),
        ("2024-02-01", 0, D("0.00"), D("0.00"), 0),
        ("2024-02-01", 1, D("10.00"), D("10.00"), 1),
        ("2024-03-01", 0, D("0.00"), D("0.00"), 0),
    ]
    # Nothing was paid at the earlier age, so there is no factor. A missing factor counts as 1.
    assert _development(con) == [(0, 2, D("0.00"), D("10.00"), None), (1, 1, D("0.00"), D("0.00"), None)]
    assert _ultimate(con) == [
        ("2024-01-01", 2, D("0.00"), D("1.0000"), D("0.00"), D("0.00")),
        ("2024-02-01", 1, D("10.00"), D("1.0000"), D("10.00"), D("0.00")),
        ("2024-03-01", 0, D("0.00"), D("1.0000"), D("0.00"), D("0.00")),
    ]
    con.close()


def test_no_reported_claims_leaves_empty_tables(tmp_path: Path) -> None:
    con = connect(tmp_path / "empty.duckdb")
    con.execute("CREATE TABLE fact_claim (claim_id VARCHAR, txn_type VARCHAR, amount DOUBLE, txn_at DATE)")
    con.execute(
        "INSERT INTO fact_claim VALUES ('Q1', 'paid', 5, DATE '2024-01-10'), ('Q2', 'reported', 0, DATE '2024-09-01')"
    )
    assert build_triangle(con, "2024-06-30") == {"claims": 0, "skipped": 1, "cells": 0, "factors": 0}
    assert (_triangle(con), _development(con), _ultimate(con)) == ([], [], [])
    con.close()
