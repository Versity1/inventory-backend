"""Restore a local development backup into a fresh disposable database and compare controls."""

import hashlib
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from urllib.parse import unquote, urlparse

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
TABLES = [
    "documents_document",
    "documents_documentline",
    "accounting_journalentry",
    "accounting_journalline",
    "inventory_stockmovement",
    "inventory_stockmovementline",
    "inventory_valuationstate",
    "inventory_inventoryvalueadjustment",
    "taxation_taxtransaction",
    "accounting_paymentallocation",
    "audit_auditevent",
]


def controls(conn):
    result = {}
    for table in TABLES:
        rows = conn.execute(
            sql.SQL("SELECT to_jsonb(t)::text FROM {} t ORDER BY id").format(sql.Identifier(table))
        ).fetchall()
        digest = hashlib.sha256()
        for row in rows:
            digest.update(row[0].encode())
            digest.update(b"\n")
        result[table] = {"rows": len(rows), "sha256": digest.hexdigest()}
    totals = conn.execute(
        "SELECT coalesce(sum(debit_minor),0),coalesce(sum(credit_minor),0) FROM accounting_journalline"
    ).fetchone()
    result["ledger_totals"] = {"debit": int(totals[0]), "credit": int(totals[1])}
    return result


def main():
    parsed = urlparse(os.environ["DATABASE_URL"])
    source_name = unquote(parsed.path.lstrip("/"))
    if parsed.hostname not in {"localhost", "127.0.0.1"} or source_name not in {
        "versity",
        "test_versity",
    }:
        raise RuntimeError("This automated drill is restricted to the local workspace databases.")
    identifier = uuid.uuid4().hex[:16]
    target = f"versity_restore_{identifier}"
    if not re.fullmatch(r"versity_restore_[a-f0-9]{16}", target):
        raise RuntimeError("Invalid disposable database target")
    backup_root = (ROOT / ".postgres" / "backups").resolve()
    if not backup_root.is_relative_to(ROOT.resolve()):
        raise RuntimeError("Backup target escaped workspace")
    backup_root.mkdir(parents=True, exist_ok=True)
    dump = backup_root / f"{identifier}.dump"
    kwargs = {
        "host": parsed.hostname,
        "port": parsed.port or 5432,
        "user": unquote(parsed.username or ""),
        "password": unquote(parsed.password or ""),
    }
    environment = os.environ.copy()
    environment["PGPASSWORD"] = kwargs["password"]
    tools = ROOT / ".tools" / "pgsql" / "bin"

    def executable(name):
        return str(tools / f"{name}.exe") if os.name == "nt" else name

    connection_args = ["-h", kwargs["host"], "-p", str(kwargs["port"]), "-U", kwargs["user"]]
    with psycopg.connect(**kwargs, dbname=source_name, autocommit=True) as source:
        before = controls(source)
        subprocess.run(
            [executable("pg_dump"), *connection_args, "-Fc", "-f", str(dump), source_name],
            env=environment,
            check=True,
        )
        created = False
        try:
            source.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target)))
            created = True
            subprocess.run(
                [
                    executable("pg_restore"),
                    *connection_args,
                    "--no-owner",
                    "--no-privileges",
                    "-d",
                    target,
                    str(dump),
                ],
                env=environment,
                check=True,
            )
            with psycopg.connect(**kwargs, dbname=target) as restored:
                after = controls(restored)
            if before != after:
                raise RuntimeError("Backup restoration did not reproduce control totals/checksums")
            (backup_root / f"{identifier}-verification.json").write_text(
                json.dumps({"matched": True, "controls": before}, indent=2), encoding="utf-8"
            )
        finally:
            if created:
                source.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(target)))
    print(
        "Backup/restore drill passed: posted source, stock, journal, tax, allocation and audit checksums match."
    )


if __name__ == "__main__":
    main()
