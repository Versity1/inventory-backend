"""Optional Windows-only PostgreSQL 18 sandbox for machines without a Docker daemon."""

import argparse
import json
import os
import secrets
import subprocess
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / ".tools"
DATA = ROOT / ".postgres"
URL = "https://get.enterprisedb.com/postgresql/postgresql-18.7-1-windows-x64-binaries.zip"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["download", "start", "stop", "status"])
    args = parser.parse_args()
    if args.action == "download":
        TOOLS.mkdir(exist_ok=True)
        archive = TOOLS / "postgresql-18.7.zip"
        if not archive.exists():
            print("Downloading official PostgreSQL 18.7 binaries.", flush=True)
            with urllib.request.urlopen(URL, timeout=120) as response, archive.open("wb") as output:
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
        with zipfile.ZipFile(archive) as source:
            target = TOOLS.resolve()
            for item in source.infolist():
                destination = (target / item.filename).resolve()
                if not destination.is_relative_to(target):
                    raise RuntimeError("Unsafe archive member")
            source.extractall(target)
        print("PostgreSQL binaries extracted inside the workspace.", flush=True)
        return
    binary = TOOLS / "pgsql" / "bin"
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    if args.action == "start":
        DATA.mkdir(exist_ok=True)
        credentials = DATA / "credentials.json"
        if not credentials.exists():
            credentials.write_text(
                json.dumps(
                    {
                        "owner_password": secrets.token_hex(24),
                        "app_password": secrets.token_hex(24),
                    }
                ),
                encoding="utf-8",
            )
        values = json.loads(credentials.read_text(encoding="utf-8"))
        password_file = DATA / "init-password"
        password_file.write_text(values["owner_password"], encoding="utf-8")
        cluster = DATA / "data"
        if not (cluster / "PG_VERSION").exists():
            subprocess.run(
                [
                    str(binary / "initdb.exe"),
                    "-D",
                    str(cluster),
                    "-U",
                    "versity_owner",
                    "--pwfile",
                    str(password_file),
                    "--auth-host=scram-sha-256",
                    "--auth-local=scram-sha-256",
                    "--encoding=UTF8",
                    "--locale=C",
                ],
                check=True,
                creationflags=flags,
            )
        status = subprocess.run(
            [str(binary / "pg_ctl.exe"), "-D", str(cluster), "status"],
            capture_output=True,
            creationflags=flags,
        )
        if status.returncode != 0:
            subprocess.run(
                [
                    str(binary / "pg_ctl.exe"),
                    "-D",
                    str(cluster),
                    "-l",
                    str(DATA / "server.log"),
                    "-o",
                    "-h 127.0.0.1 -p 5438",
                    "-w",
                    "start",
                ],
                check=True,
                creationflags=flags,
            )
        import psycopg
        from psycopg import sql

        with psycopg.connect(
            host="127.0.0.1",
            port=5438,
            user="versity_owner",
            password=values["owner_password"],
            dbname="postgres",
            autocommit=True,
        ) as conn:
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='versity_app'").fetchone():
                conn.execute(
                    sql.SQL("CREATE ROLE versity_app LOGIN PASSWORD {}").format(
                        sql.Literal(values["app_password"])
                    )
                )
            if not conn.execute("SELECT 1 FROM pg_database WHERE datname='versity'").fetchone():
                conn.execute("CREATE DATABASE versity OWNER versity_owner")
        print(
            "PostgreSQL 18 is ready on 127.0.0.1:5438; credentials stay in .postgres/credentials.json.",
            flush=True,
        )
    else:
        subprocess.run(
            [str(binary / "pg_ctl.exe"), "-D", str(DATA / "data"), args.action],
            check=True,
            creationflags=flags,
        )


if __name__ == "__main__":
    main()
