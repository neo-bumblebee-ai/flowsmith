from __future__ import annotations

from pathlib import Path

from warehouse.dims import build_dimensions, lookup_as_of, scd2_overlap_count
from warehouse.sqlutil import connect
from warehouse.staging import stage_all


def _prepared(tmp_path: Path, data_dir: Path):
    con = connect(tmp_path / "dims.duckdb")
    stage_all(con, data_dir)
    build_dimensions(con)
    return con


def test_date_and_static_dimensions(tmp_path: Path, data_dir: Path) -> None:
    con = _prepared(tmp_path, data_dir)
    days = con.execute("SELECT COUNT(*) FROM dim_date").fetchone()
    assert days is not None and days[0] == 366
    countries = con.execute("SELECT COUNT(*) FROM dim_country").fetchone()
    assert countries is not None and countries[0] == 5
    product = con.execute("SELECT line_of_business FROM dim_product WHERE product_code = 'TC'").fetchone()
    assert product == ("trade_credit",)
    con.close()


def test_policyholder_and_buyer_scd2(tmp_path: Path, data_dir: Path) -> None:
    con = _prepared(tmp_path, data_dir)
    holder = con.execute(
        """
        SELECT country_code, is_current
        FROM dim_policyholder
        WHERE policyholder_id = 'PH001'
        ORDER BY effective_from
        """
    ).fetchall()
    assert holder == [("US", False), ("GB", True)]
    buyer = con.execute(
        """
        SELECT risk_grade, is_current
        FROM dim_buyer
        WHERE buyer_id = 'BY001'
        ORDER BY effective_from
        """
    ).fetchall()
    assert buyer == [("A", False), ("BBB", True)]
    limit = con.execute(
        """
        SELECT CAST(approved_amount AS DOUBLE), is_current
        FROM dim_credit_limit
        WHERE limit_id = 'CL001'
        ORDER BY effective_from
        """
    ).fetchall()
    assert limit == [(100000.0, False), (150000.0, True)]
    assert scd2_overlap_count(con, "dim_policyholder", "policyholder_id") == 0
    assert scd2_overlap_count(con, "dim_buyer", "buyer_id") == 0
    assert scd2_overlap_count(con, "dim_policy", "policy_id") == 0
    assert scd2_overlap_count(con, "dim_credit_limit", "limit_id") == 0
    february = lookup_as_of(con, "dim_policyholder", "policyholder_id", "PH001", "2024-02-15", ["country_code"])
    july = lookup_as_of(con, "dim_policyholder", "policyholder_id", "PH001", "2024-07-15", ["country_code"])
    assert february == ("US",)
    assert july == ("GB",)
    con.close()
