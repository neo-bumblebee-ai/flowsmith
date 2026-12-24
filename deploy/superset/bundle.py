"""Turn a dashboard YAML file into a Superset assets bundle (a zip of YAML files).

Every asset gets a UUID derived from its name, so importing again updates the same database,
datasets, charts and dashboard instead of adding copies.
"""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from typing import Any

import yaml

DATABASE = "Northwind"
DATABASE_FILE = f"databases/{DATABASE}.yaml"
_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/neo-bumblebee-ai/flowsmith/superset")
_VIZ = {
    "number": "big_number_total",
    "line": "echarts_timeseries_line",
    "bar": "echarts_timeseries_bar",
    "pie": "pie",
    "heatmap": "heatmap_v2",
    "table": "table",
}


def uid(*parts: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, "/".join(parts)))


def _where(expression: str) -> dict[str, Any]:
    return {"expressionType": "SQL", "clause": "WHERE", "sqlExpression": expression}


def chart_params(chart: dict[str, Any], table: dict[str, Any]) -> dict[str, Any]:
    """The Superset form data of one chart."""
    kind = chart["type"]
    names = chart.get("metrics") or [chart["metric"]] if kind != "table" else []
    fmt = table["metrics"][names[0]]["format"] if names else "SMART_NUMBER"
    params: dict[str, Any] = {
        "viz_type": _VIZ[kind],
        "adhoc_filters": [_where(chart["where"])] if "where" in chart else [],
        "row_limit": chart.get("limit", 1000),
        "color_scheme": "supersetColors",
    }
    if kind == "number":
        params |= {
            "metric": names[0],
            "y_axis_format": fmt,
            "subheader": chart.get("note", ""),
            "header_font_size": 0.5,
            "subheader_font_size": 0.2,
        }
    elif kind == "line":
        params |= {
            "x_axis": table["time"],
            "time_grain_sqla": "P1M",
            "metrics": names,
            "groupby": [chart["series"]] if "series" in chart else [],
            "y_axis_format": fmt,
            "x_axis_time_format": "%b",
            "markerEnabled": True,
            "show_legend": True,
            "rich_tooltip": True,
        }
    elif kind == "bar":
        params |= {
            "x_axis": chart["by"],
            "metrics": names,
            "groupby": [],
            "y_axis_format": fmt,
            "show_value": True,
            "show_legend": False,
            "x_axis_sort": names[0],
            "x_axis_sort_asc": False,
        }
    elif kind == "pie":
        params |= {
            "groupby": [chart["by"]],
            "metric": names[0],
            "number_format": fmt,
            "label_type": "value",
            "donut": True,
            "innerRadius": 45,
            "outerRadius": 70,
            "show_labels": True,
            "show_legend": True,
            "sort_by_metric": True,
        }
    elif kind == "heatmap":
        params |= {
            "x_axis": chart["x"],
            "groupby": chart["y"],
            "metric": names[0],
            "sort_x_axis": "alpha_asc",
            "sort_y_axis": "alpha_desc",
            "normalize_across": "heatmap",
            "linear_color_scheme": "schemeBlues",
            "value_bounds": [None, None],
            "y_axis_format": fmt,
            "show_values": True,
            "show_legend": False,
            "show_percentage": False,
            "xscale_interval": 1,
            "yscale_interval": 1,
            "left_margin": "auto",
            "bottom_margin": "auto",
        }
    elif kind == "table":
        params |= {
            "query_mode": "raw",
            "all_columns": chart["columns"],
            "order_by_cols": [json.dumps([chart["sort"], False])],
            "show_cell_bars": False,
            "table_timestamp_format": "%Y-%m-%d",
            "column_config": {
                name: {"d3NumberFormat": ".0%" if name.endswith("_pct") else ",d"}
                for name in chart["columns"]
                if table["columns"][name].startswith(("numeric", "double"))
            },
        }
    return params


def chart_query(chart: dict[str, Any], table: dict[str, Any]) -> dict[str, Any]:
    """The chart's query for /api/v1/chart/data. bootstrap.py runs it to prove the chart has data."""
    query: dict[str, Any] = {"row_limit": chart.get("limit", 1000), "filters": [], "extras": {}}
    if "where" in chart:
        query["extras"]["where"] = f"({chart['where']})"
    if chart["type"] == "table":
        return query | {"columns": chart["columns"], "orderby": [[chart["sort"], False]], "metrics": []}
    keys = [chart.get(key) for key in ("by", "x", "y", "series")]
    if chart["type"] == "line":
        keys.append(table["time"])
    return query | {"columns": [k for k in keys if k], "metrics": chart.get("metrics") or [chart["metric"]]}


def _dataset(spec: dict[str, Any], name: str) -> dict[str, Any]:
    table = spec["tables"][name]
    return {
        "table_name": name,
        "main_dttm_col": table.get("time"),
        "schema": spec["schema"],
        "sql": None,
        "params": None,
        "metrics": [
            {
                "metric_name": metric,
                "verbose_name": item["label"],
                "expression": item["sql"],
                "d3format": item["format"],
                "metric_type": None,
            }
            for metric, item in table["metrics"].items()
        ],
        "columns": [
            {
                "column_name": column,
                "verbose_name": column.removesuffix("_flag")
                .replace("_", " ")
                .capitalize()
                .replace(" id", " ID")
                .replace("Dq", "DQ"),
                "is_dttm": kind == "date",
                "is_active": True,
                "type": kind.upper(),
                "groupby": True,
                "filterable": True,
            }
            for column, kind in table["columns"].items()
        ],
        "uuid": uid(spec["slug"], "dataset", name),
        "version": "1.0.0",
        "database_uuid": uid("database"),
    }


def _dashboard(spec: dict[str, Any]) -> dict[str, Any]:
    ids = {name: number for number, name in enumerate(spec["charts"], start=1)}
    rows = [f"ROW-{number}" for number in range(1, len(spec["layout"]) + 1)]
    position: dict[str, Any] = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": rows, "parents": ["ROOT_ID"]},
        "HEADER_ID": {"type": "HEADER", "id": "HEADER_ID", "meta": {"text": spec["title"]}},
    }
    for row_id, row in zip(rows, spec["layout"], strict=True):
        children = [f"CHART-{ids[name]}" for name in row["charts"]]
        position[row_id] = {
            "type": "ROW",
            "id": row_id,
            "children": children,
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        }
        for child, (name, width) in zip(children, row["charts"].items(), strict=True):
            position[child] = {
                "type": "CHART",
                "id": child,
                "children": [],
                "parents": ["ROOT_ID", "GRID_ID", row_id],
                "meta": {
                    "chartId": ids[name],
                    "uuid": uid(spec["slug"], "chart", name),
                    "sliceName": name,
                    "width": width,
                    "height": row["height"],
                },
            }
    metadata: dict[str, Any] = {
        "refresh_frequency": spec.get("refresh_seconds", 0),
        "color_scheme": "supersetColors",
        "cross_filters_enabled": True,
        "native_filter_configuration": [],
    }
    if "filter" in spec:
        item = spec["filter"]
        metadata["native_filter_configuration"] = [
            {
                "id": "NATIVE_FILTER-currency",
                "name": item["name"],
                "type": "NATIVE_FILTER",
                "filterType": "filter_select",
                "targets": [
                    {
                        "column": {"name": item["column"]},
                        "datasetUuid": uid(spec["slug"], "dataset", item["table"]),
                    }
                ],
                "defaultDataMask": {
                    "extraFormData": {"filters": [{"col": item["column"], "op": "IN", "val": [item["default"]]}]},
                    "filterState": {"value": [item["default"]], "label": item["default"]},
                },
                # One required value: amounts in different currencies must never be added up.
                "controlValues": {
                    "multiSelect": False,
                    "enableEmptyFilter": True,
                    "defaultToFirstItem": False,
                    "searchAllOptions": False,
                    "inverseSelection": False,
                },
                "cascadeParentIds": [],
                "scope": {
                    "rootPath": ["ROOT_ID"],
                    "excluded": [ids[name] for name, chart in spec["charts"].items() if chart.get("unfiltered")],
                },
            }
        ]
    return {
        "dashboard_title": spec["title"],
        "description": None,
        "css": "",
        "slug": spec["slug"],
        "uuid": uid(spec["slug"], "dashboard"),
        "position": position,
        "metadata": metadata,
        "published": True,
        "version": "1.0.0",
    }


def build(spec: dict[str, Any], uri: str) -> bytes:
    """Return the zip. ``uri`` must carry a masked password; the real one goes in the import call."""
    files: dict[str, Any] = {
        "metadata.yaml": {"version": "1.0.0", "type": "assets", "timestamp": "2026-01-01T00:00:00+00:00"},
        DATABASE_FILE: {
            "database_name": DATABASE,
            "sqlalchemy_uri": uri,
            "expose_in_sqllab": True,
            "allow_run_async": False,
            "allow_ctas": False,
            "allow_cvas": False,
            "allow_dml": False,
            "allow_csv_upload": False,
            "extra": {},
            "uuid": uid("database"),
            "version": "1.0.0",
        },
        f"dashboards/{spec['slug']}.yaml": _dashboard(spec),
    }
    for name in spec["tables"]:
        files[f"datasets/{DATABASE}/{name}.yaml"] = _dataset(spec, name)
    for number, (name, chart) in enumerate(spec["charts"].items(), start=1):
        files[f"charts/{spec['slug']}_{number}.yaml"] = {
            "slice_name": name,
            "viz_type": _VIZ[chart["type"]],
            "params": chart_params(chart, spec["tables"][chart["table"]]),
            "cache_timeout": None,
            "uuid": uid(spec["slug"], "chart", name),
            "version": "1.0.0",
            "dataset_uuid": uid(spec["slug"], "dataset", chart["table"]),
        }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(f"bundle/{path}", yaml.safe_dump(content, sort_keys=False))
    return out.getvalue()
