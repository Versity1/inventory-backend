from django.core.management.base import BaseCommand

from apps.integrations.tasks import drain


class Command(BaseCommand):
    help = "Process a bounded outbox batch locally, using the same handlers as Celery."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        count = drain(max(1, min(options["limit"], 1000)))
        self.stdout.write(f"Processed {count} outbox events.")
