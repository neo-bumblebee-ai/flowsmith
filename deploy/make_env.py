"""Write .env for the local demo with random passwords, unless it exists. Prints no values."""

from __future__ import annotations

import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    target = ROOT / ".env"
    if target.exists():
        return
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    filled = [line.replace("replace-me", secrets.token_urlsafe(32)) for line in lines]
    target.touch(mode=0o600)
    target.write_text("\n".join(filled) + "\n", encoding="utf-8")
    print("wrote .env with random local passwords")


if __name__ == "__main__":
    main()
