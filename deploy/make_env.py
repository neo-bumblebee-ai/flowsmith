"""Write .env for the local demo with random passwords. Prints no values.

An existing .env keeps every value it has. Settings added to .env.example since are appended.
"""

from __future__ import annotations

import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    target = ROOT / ".env"
    current = target.read_text(encoding="utf-8") if target.exists() else ""
    known = {line.split("=", 1)[0].strip() for line in current.splitlines() if "=" in line}
    example = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    wanted = [line for line in example if "=" in line and line.split("=", 1)[0] not in known] if current else example
    if not wanted:
        return
    filled = [line.replace("replace-me", secrets.token_urlsafe(32)) for line in wanted]
    target.touch(mode=0o600)
    if current and not current.endswith("\n"):
        current += "\n"
    target.write_text(current + "\n".join(filled) + "\n", encoding="utf-8")
    print("added new settings to .env" if current else "wrote .env with random local passwords")


if __name__ == "__main__":
    main()
