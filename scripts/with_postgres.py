"""Run the project Python with workspace-local PostgreSQL credentials, without printing them."""

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

root = Path(__file__).resolve().parents[1]
credentials = json.loads((root / ".postgres" / "credentials.json").read_text(encoding="utf-8"))
profile = os.environ.get("VERSITY_DB_PROFILE", "owner")
user = "versity_app" if profile == "app" else "versity_owner"
password = credentials["app_password" if profile == "app" else "owner_password"]
environment = os.environ.copy()
environment["DATABASE_URL"] = f"postgresql://{user}:{quote(password)}@127.0.0.1:5438/versity"
raise SystemExit(subprocess.call([sys.executable, *sys.argv[1:]], env=environment, cwd=root))
