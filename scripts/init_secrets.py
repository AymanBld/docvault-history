"""Génère une seule fois les mots de passe de PostgreSQL et de Nextcloud."""
from __future__ import annotations

import os
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile

CONFIG = Path("/run/agent")


def write_config(path: Path, value: str, mode: int, uid: int = 0) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        file.write(value + "\n")
    try:
        tmp.chmod(mode)
        os.chown(tmp, uid, uid)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def main() -> None:
    for name in ("db-password", "nextcloud-password"):
        path = CONFIG / name
        if not path.exists():
            write_config(path, secrets.token_urlsafe(32), 0o644)

    password = (CONFIG / "db-password").read_text(encoding="utf-8").strip()
    write_config(CONFIG / "pgpass", f"postgres:5432:docvault:docvault:{password}", 0o600, uid=1000)


if __name__ == "__main__":
    main()
