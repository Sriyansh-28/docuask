"""Run the API on your own computer, with a Postgres, without Docker.

python scripts/dev.py                                    # http://localhost:8000
python scripts/dev.py app.server:root --port 8080        # with the built web page

The database is kept in backend/.postgres. Everything after the file name goes to
uvicorn. Needs backend/requirements-dev.txt.
"""

import os
import subprocess
import sys
from pathlib import Path

import pixeltable_pgserver
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from app.migrate import ROLE, migrate  # noqa: E402

PASSWORD = "only-for-this-computer"


def main() -> None:
    arguments = sys.argv[1:] or ["app.main:app", "--reload"]
    print("Starting Postgres. The first time takes half a minute.", flush=True)
    with pixeltable_pgserver.get_server(BACKEND / ".postgres", cleanup_mode="stop") as server:
        owner_url = server.get_uri()
        migrate(owner_url, PASSWORD)
        env = os.environ | {
            "DATABASE_URL": make_conninfo(owner_url, user=ROLE, password=PASSWORD),
            # Always the same, so that a restart doesn't forget your documents.
            "SESSION_SECRET": "only-for-development-on-this-computer",
            "STATIC_DIR": str(ROOT / "frontend" / "dist"),
        }
        try:
            subprocess.run([sys.executable, "-m", "uvicorn", *arguments], cwd=BACKEND, env=env)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
