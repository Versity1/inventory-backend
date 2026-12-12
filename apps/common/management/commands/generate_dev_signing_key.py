from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = (
        "Generate a local-only evidence signing key; production uses a separately managed KMS key."
    )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError(
                "Local signing keys are only available in DEBUG development settings."
            )
        path = settings.BASE_DIR / ".secrets" / "evidence-development.pem"
        if path.exists():
            self.stdout.write("A local development signing key already exists.")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        self.stdout.write(
            f"Created {path}; configure EVIDENCE_SIGNING_PROVIDER=local-development and EVIDENCE_LOCAL_KEY."
        )
