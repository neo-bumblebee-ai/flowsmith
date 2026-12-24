"""Branding, features and visitor access for Superset. Secrets come from the environment."""

import os

FAVICONS = [{"href": "/static/assets/images/northwind.svg"}]
SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]
APP_NAME = "Northwind Analytics"

# A visitor without a login gets Superset's built-in read-only Public role. With DASHBOARD_RBAC that
# role opens only the dashboards bootstrap.py gives it, and data only through their charts.
PUBLIC_ROLE_LIKE = "Public"
FEATURE_FLAGS = {"DASHBOARD_RBAC": True}
ENABLE_PROXY_FIX = True
SQL_MAX_ROW = ROW_LIMIT = 10_000

# In memory, so visitors never write to Superset's own database and repeat views skip Postgres.
_CACHE = {"CACHE_TYPE": "SimpleCache", "CACHE_THRESHOLD": 1000}
DATA_CACHE_CONFIG = {**_CACHE, "CACHE_DEFAULT_TIMEOUT": 300, "CACHE_KEY_PREFIX": "data_"}
FILTER_STATE_CACHE_CONFIG = {**_CACHE, "CACHE_DEFAULT_TIMEOUT": 86_400, "CACHE_KEY_PREFIX": "filter_"}

_TOKENS = {
    "brandAppName": APP_NAME,
    "brandLogoAlt": APP_NAME,
    "brandLogoUrl": "/static/assets/images/northwind.svg",
    "brandLogoHref": "/superset/dashboard/northwind-warehouse/",
    "brandLogoHeight": "28px",
    "brandLogoMargin": "12px 0",
    "colorPrimary": "#4F6BED",
    "colorLink": "#4F6BED",
    "colorError": "#E5484D",
    "colorWarning": "#F5A524",
    "colorSuccess": "#17A673",
    "colorInfo": "#3BA7F0",
    "borderRadius": 10,
    "fontFamily": "Inter, Helvetica, Arial, sans-serif",
}
THEME_DEFAULT = {"token": {**_TOKENS, "colorBgLayout": "#F3F5FA"}, "algorithm": "default"}
THEME_DARK = {
    "token": {
        **_TOKENS,
        "colorPrimary": "#7C93FF",
        "colorLink": "#7C93FF",
        "colorBgBase": "#0E1424",
        "colorBgLayout": "#0A0F1C",
        "colorBgContainer": "#141C30",
        "colorBgElevated": "#1A2440",
        "colorSplit": "#22304F",
        "colorBorder": "#2C3B5E",
        "colorBorderSecondary": "#22304F",
    },
    "algorithm": "dark",
}

EXTRA_CATEGORICAL_COLOR_SCHEMES = [
    {
        "id": "northwind",
        "description": "",
        "label": "Northwind",
        "isDefault": True,
        "colors": ["#4F6BED", "#17A673", "#F5A524", "#E5484D", "#9B6DFF", "#3BA7F0", "#EC6A9C", "#7A869F"],
    }
]
EXTRA_SEQUENTIAL_COLOR_SCHEMES = [
    {
        "id": "northwind_blue",
        "description": "",
        "label": "Northwind blue",
        "isDiverging": False,
        "colors": ["#E4E9FD", "#A9B8F7", "#6F87F1", "#4F6BED", "#2A3FA8"],
    },
    {
        "id": "northwind_risk",
        "description": "",
        "label": "Northwind risk",
        "isDiverging": True,
        "colors": ["#17A673", "#9BD3A8", "#F7DC8B", "#F2994A", "#E5484D"],
    },
]
