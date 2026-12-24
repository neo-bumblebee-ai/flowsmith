"""Branding and features for the local Superset. Secrets come from the environment."""

import os

FAVICONS = [{"href": "/static/assets/images/northwind.svg"}]
SECRET_KEY = os.environ["SUPERSET_SECRET_KEY"]
APP_NAME = "Northwind Analytics"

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
