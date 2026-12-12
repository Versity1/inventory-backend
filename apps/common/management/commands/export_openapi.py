import json
from pathlib import Path

from django.core.management.base import BaseCommand

from config.api import api


class Command(BaseCommand):
    help = "Export the complete versioned frontend OpenAPI contract."

    def add_arguments(self, parser):
        parser.add_argument("--output", default="docs/openapi.json")

    def handle(self, *args, **options):
        path = Path(options["output"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(api.get_openapi_schema(path_prefix="/api/v1"), indent=2), encoding="utf-8"
        )
        self.stdout.write(f"Wrote {path}.")
