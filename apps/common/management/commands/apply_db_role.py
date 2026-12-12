import re

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from apps.common.db_integrity import IMMUTABLE_TABLES


class Command(BaseCommand):
    help = (
        "Grant an existing non-owner application role required access, excluding ledger mutation."
    )

    def add_arguments(self, parser):
        parser.add_argument("--role", required=True)

    def handle(self, *args, **options):
        role = options["role"]
        if connection.vendor != "postgresql":
            raise CommandError("PostgreSQL is required.")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", role):
            raise CommandError("Use a simple PostgreSQL role identifier.")
        quote = connection.ops.quote_name
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT rolsuper, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname=%s", [role]
            )
            properties = cursor.fetchone()
            if properties is None or any(properties):
                raise CommandError(
                    "Create a non-superuser, non-CREATEROLE, non-CREATEDB application role first."
                )
            cursor.execute(
                "SELECT 1 FROM pg_tables WHERE schemaname='public' AND tableowner=%s LIMIT 1",
                [role],
            )
            if cursor.fetchone():
                raise CommandError("The application role must not own tables.")
            cursor.execute(f"GRANT USAGE ON SCHEMA public TO {quote(role)}")
            cursor.execute(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {quote(role)}"
            )
            cursor.execute(
                f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {quote(role)}"
            )
            for table in IMMUTABLE_TABLES:
                cursor.execute(
                    f"REVOKE UPDATE, DELETE, TRUNCATE ON TABLE {quote(table)} FROM {quote(role)}"
                )
                cursor.execute(
                    "SELECT has_table_privilege(%s,%s,'UPDATE,DELETE,TRUNCATE')", [role, table]
                )
                if cursor.fetchone()[0]:
                    raise CommandError("An inherited privilege still permits ledger mutation.")
        self.stdout.write(
            self.style.SUCCESS(f"Applied and checked application privileges for {role}.")
        )
