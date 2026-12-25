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
    "trend": "big_number",
    "line": "echarts_timeseries_line",
    "bar": "echarts_timeseries_bar",
    "combo": "mixed_timeseries",
    "heatmap": "heatmap_v2",
    "sunburst": "sunburst_v2",
    "bubble": "bubble_v2",
    "score": "table",
    "table": "table",
}
_RED, _GREEN = "#E5484D", "#17A673"
# Cell colours, by column or metric name.
_HIGHLIGHT = {
    "loss_ratio": [(">", 0.8, _RED), ("<", 0.4, _GREEN)],
    "result": [("<", 0, _RED)],
    "utilization_pct": [(">", 0.9, _RED)],
    "headroom": [("<", 0, _RED)],
    "steps_failed": [(">", 0, _RED)],
    "drift_blocked": [(">", 0, _RED)],
}


def uid(*parts: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, "/".join(parts)))


def _list(value: Any) -> list[str]:
    return value if isinstance(value, list) else [value] if value else []


def _follows_period(chart: dict[str, Any], table: dict[str, Any]) -> bool:
    """A chart of the latest position ignores the Period filter; an earlier period would empty it."""
    return "time" in table and "is_latest" not in chart.get("where", "")


def _filters(chart: dict[str, Any], table: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if "where" in chart:
        found.append({"expressionType": "SQL", "clause": "WHERE", "sqlExpression": chart["where"]})
    if _follows_period(chart, table):  # the dashboard's Period filter fills this in
        found.append(
            {
                "expressionType": "SIMPLE",
                "clause": "WHERE",
                "subject": table["time"],
                "operator": "TEMPORAL_RANGE",
                "comparator": "No filter",
            }
        )
    return found


def _highlights(names: list[str]) -> list[dict[str, Any]]:
    return [
        {"column": name, "operator": operator, "targetValue": target, "colorScheme": color}
        for name in names
        for operator, target, color in _HIGHLIGHT.get(name, [])
    ]


def chart_params(chart: dict[str, Any], table: dict[str, Any]) -> dict[str, Any]:
    """The Superset form data of one chart."""
    kind, metrics = chart["type"], table["metrics"]
    names = _list(chart.get("metrics") or chart.get("metric"))
    fmt = metrics[names[0]]["format"] if names else "SMART_NUMBER"
    params: dict[str, Any] = {
        "viz_type": _VIZ[kind],
        "adhoc_filters": _filters(chart, table),
        "row_limit": chart.get("limit", 1000),
        "color_scheme": "northwind",
    }
    if kind in ("number", "trend"):
        params |= {
            "metric": names[0],
            "y_axis_format": fmt,
            "subtitle": chart.get("note", ""),
            "header_font_size": 0.4,
            "subtitle_font_size": 0.125,
        }
    if kind == "trend":
        params |= {
            "x_axis": table["time"],
            "time_grain_sqla": "P1M",
            "aggregation": "LAST_VALUE" if chart.get("last") else "raw",
            "show_trend_line": True,
            "start_y_axis_at_zero": True,
            "color_picker": {"r": 79, "g": 107, "b": 237, "a": 1},
        }
    elif kind == "line":
        params |= {
            "x_axis": table["time"],
            "time_grain_sqla": "P1M",
            "metrics": names,
            "groupby": _list(chart.get("series")),
            "y_axis_format": fmt,
            "x_axis_time_format": "%b",
            "seriesType": "line",
            "markerEnabled": True,
            "show_legend": True,
            "rich_tooltip": True,
        }
    elif kind == "bar":
        params |= {
            "x_axis": chart.get("by", table.get("time")),
            "metrics": names,
            "groupby": _list(chart.get("series")),
            "y_axis_format": fmt,
            "stack": "Stack" if "series" in chart else None,
            "show_value": "series" not in chart,
            "show_legend": "series" in chart,
            "rich_tooltip": True,
            "truncate_metric": True,
        }
        if chart.get("series") == "grade_rank":  # best grade first
            params |= {"sort_series_type": "name", "sort_series_ascending": True}
        if "by" in chart:
            horizontal = chart.get("horizontal", False)
            if "series" in chart:  # a split bar sorts by the sum of its parts
                order = "name" if chart.get("by_name") else "sum"
            else:
                order = chart["by"] if chart.get("by_name") else names[0]
            params |= {
                "orientation": "horizontal" if horizontal else "vertical",
                "x_axis_sort": order,
                "x_axis_sort_asc": bool(horizontal or chart.get("by_name")),
                "xAxisForceCategorical": True,
            }
        else:
            params |= {"time_grain_sqla": "P1M", "x_axis_time_format": "%b"}
    elif kind == "combo":
        line = chart["line"]
        params |= {
            "x_axis": chart.get("by", table.get("time")),
            "time_grain_sqla": "P1M",
            "x_axis_time_format": "%b",
            "xAxisForceCategorical": "by" in chart,
            "metrics": names,
            "groupby": [],
            "seriesType": "bar",
            "y_axis_format": fmt,
            "metrics_b": [line],
            "groupby_b": [],
            "adhoc_filters_b": _filters(chart, table),
            "seriesTypeB": "line",
            "yAxisIndexB": 1,
            "markerEnabledB": True,
            "y_axis_format_secondary": metrics[line]["format"],
            "row_limit_b": 1000,
            "show_legend": True,
            "rich_tooltip": True,
            "truncate_metric": True,
        }
    elif kind == "sunburst":
        params |= {"columns": chart["by"], "metric": names[0], "number_format": fmt, "show_labels": True}
    elif kind == "bubble":
        x, y, size = chart["x"], chart["y"], chart["size"]
        params |= {
            "entity": chart["entity"],
            "series": chart["series"],
            "x": x,
            "y": y,
            "size": size,
            "max_bubble_size": "25",
            "opacity": 0.6,
            "xAxisFormat": metrics[x]["format"],
            "y_axis_format": ".0%",
            "tooltipSizeFormat": metrics[size]["format"],
            "x_axis_label": metrics[x]["label"],
            "y_axis_label": metrics[y]["label"],
            "x_axis_title_margin": 30,
            "y_axis_title_margin": 45,
            "show_legend": True,
        }
    elif kind == "heatmap":
        params |= {
            "x_axis": chart["x"],
            "groupby": chart["y"],
            "metric": names[0],
            "sort_x_axis": "alpha_asc",
            "sort_y_axis": "alpha_desc",
            "normalize_across": "heatmap",
            "linear_color_scheme": chart.get("scheme", "northwind_blue"),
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
    elif kind == "score":
        params |= {
            "query_mode": "aggregate",
            "groupby": chart["by"],
            "metrics": names,
            "timeseries_limit_metric": chart["sort"],
            "order_desc": True,
            "include_search": chart["limit"] > 50,
            "page_length": 20 if chart["limit"] > 50 else 0,
            "show_cell_bars": False,
            "show_totals": True,
            "conditional_formatting": _highlights(names),
        }
    elif kind == "table":
        params |= {
            "query_mode": "raw",
            "all_columns": chart["columns"],
            "order_by_cols": [json.dumps([chart["sort"], False])],
            "include_search": chart["limit"] > 50,
            "page_length": 20 if chart["limit"] > 50 else 0,
            "show_cell_bars": False,
            "table_timestamp_format": "%Y-%m-%d",
            "conditional_formatting": _highlights(chart["columns"]),
            "column_config": {
                name: {"d3NumberFormat": ".0%" if name.endswith("_pct") else ",.0f"}
                for name in chart["columns"]
                if table["columns"][name].startswith(("numeric", "double"))
            },
        }
    return params | chart.get("options", {})


def chart_query(chart: dict[str, Any], table: dict[str, Any]) -> dict[str, Any]:
    """The chart's query for /api/v1/chart/data. bootstrap.py runs it to prove the chart has data."""
    query: dict[str, Any] = {"row_limit": chart.get("limit", 1000), "filters": [], "extras": {}}
    if "where" in chart:
        query["extras"]["where"] = f"({chart['where']})"
    if chart["type"] == "table":
        return query | {"columns": chart["columns"], "orderby": [[chart["sort"], False]], "metrics": []}
    measures = ("x", "y", "size") if chart["type"] == "bubble" else ("line",)
    keys = ("entity", "series") if chart["type"] == "bubble" else ("by", "x", "y", "series")
    columns = [name for key in keys for name in _list(chart.get(key))]
    if chart["type"] in ("line", "trend", "combo", "bar") and "by" not in chart:
        columns.append(table["time"])
    metrics = _list(chart.get("metrics") or chart.get("metric"))
    return query | {"columns": columns, "metrics": metrics + [chart[key] for key in measures if key in chart]}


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


def _native_filter(spec: dict[str, Any], item: dict[str, Any], ids: dict[str, int]) -> dict[str, Any]:
    """One entry of the filter bar. A chart without the column is left out of the filter's scope."""
    if "divider" in item:
        name = item["divider"]
        return {
            "id": f"NATIVE_FILTER_DIVIDER-{uid(spec['slug'], 'divider', name)[:8]}",
            "type": "DIVIDER",
            "title": name,
            "description": "",
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        }
    kind = item.get("type", "select")
    if kind == "time":
        out = [
            ids[name]
            for name, chart in spec["charts"].items()
            if not _follows_period(chart, spec["tables"][chart["table"]])
        ]
    else:
        out = [
            ids[name]
            for name, chart in spec["charts"].items()
            if item["column"] not in spec["tables"][chart["table"]]["columns"]
        ]
    entry: dict[str, Any] = {
        "id": filter_id(spec, item["name"]),
        "name": item["name"],
        "type": "NATIVE_FILTER",
        "filterType": f"filter_{kind}",
        "targets": [{}],
        "defaultDataMask": {"extraFormData": {}, "filterState": {}},
        "controlValues": {"enableEmptyFilter": False},
        "cascadeParentIds": [filter_id(spec, item["parent"])] if "parent" in item else [],
        "scope": {"rootPath": ["ROOT_ID"], "excluded": out},
        "description": "",
    }
    if kind == "select":
        entry["targets"] = [
            {"column": {"name": item["column"]}, "datasetUuid": uid(spec["slug"], "dataset", item["table"])}
        ]
        # A filter with a default is required and takes one value: amounts in different
        # currencies must never be added up.
        entry["controlValues"] = {
            "multiSelect": item.get("multi", False),
            "enableEmptyFilter": "default" in item,
            "defaultToFirstItem": False,
            "searchAllOptions": False,
            "inverseSelection": False,
        }
        if "default" in item:
            entry["defaultDataMask"] = {
                "extraFormData": {"filters": [{"col": item["column"], "op": "IN", "val": [item["default"]]}]},
                "filterState": {"value": [item["default"]], "label": item["default"]},
            }
    return entry


def filter_id(spec: dict[str, Any], name: str) -> str:
    return f"NATIVE_FILTER-{uid(spec['slug'], 'filter', name)[:12]}"


def _dashboard(spec: dict[str, Any]) -> dict[str, Any]:
    ids = {name: number for number, name in enumerate(spec["charts"], start=1)}
    tabs = {f"TAB-{number}": title for number, title in enumerate(spec["tabs"], start=1)}
    position: dict[str, Any] = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["TABS-1"]},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": [], "parents": ["ROOT_ID"]},
        "HEADER_ID": {"type": "HEADER", "id": "HEADER_ID", "meta": {"text": spec["title"]}},
        "TABS-1": {"type": "TABS", "id": "TABS-1", "children": list(tabs), "parents": ["ROOT_ID"], "meta": {}},
    }
    for tab_id, title in tabs.items():
        rows = {f"ROW-{tab_id}-{number}": row for number, row in enumerate(spec["tabs"][title], start=1)}
        above = ["ROOT_ID", "TABS-1", tab_id]
        position[tab_id] = {
            "type": "TAB",
            "id": tab_id,
            "children": list(rows),
            "parents": above[:2],
            "meta": {"text": title, "defaultText": "Tab title", "placeholder": "Tab title"},
        }
        for row_id, row in rows.items():
            children = [f"CHART-{ids[name]}" for name in row["charts"]]
            position[row_id] = {
                "type": "ROW",
                "id": row_id,
                "children": children,
                "parents": above,
                "meta": {"background": "BACKGROUND_TRANSPARENT"},
            }
            for child, (name, width) in zip(children, row["charts"].items(), strict=True):
                position[child] = {
                    "type": "CHART",
                    "id": child,
                    "children": [],
                    "parents": [*above, row_id],
                    "meta": {
                        "chartId": ids[name],
                        "uuid": uid(spec["slug"], "chart", name),
                        "sliceName": name,
                        "width": width,
                        "height": row["height"],
                    },
                }
    return {
        "dashboard_title": spec["title"],
        "description": None,
        "css": "",
        "slug": spec["slug"],
        "uuid": uid(spec["slug"], "dashboard"),
        "position": position,
        "metadata": {
            "refresh_frequency": spec.get("refresh_seconds", 0),
            "color_scheme": "northwind",
            "label_colors": spec.get("colors", {}),
            "cross_filters_enabled": True,
            "native_filter_configuration": [_native_filter(spec, item, ids) for item in spec.get("filters", [])],
        },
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
