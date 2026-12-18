import os
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env")
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "development-only-versity-stock-local-secret")
DEBUG = False
ALLOWED_HOSTS = [
    v for v in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,192.168.93.72").split(",") if v
]
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "django_otp",
    "django_otp.plugins.otp_totp",
    "django_otp.plugins.otp_static",
    "apps.common",
    "apps.identity",
    "apps.organizations",
    "apps.catalog",
    "apps.taxation",
    "apps.documents",
    "apps.accounting",
    "apps.inventory",
    "apps.purchasing",
    "apps.sales",
    "apps.audit",
    "apps.integrations",
    "apps.reporting",
]
MIDDLEWARE = [
    "apps.common.middleware.RequestIDMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django_otp.middleware.OTPMiddleware",
    "apps.common.middleware.APICSRFMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
database_url = urlparse(os.getenv("DATABASE_URL", "sqlite:///db.sqlite3"))
if database_url.scheme == "sqlite":
    sqlite_name = unquote(database_url.path.removeprefix("/"))
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / (sqlite_name or "db.sqlite3"),
            "OPTIONS": {"timeout": 10, "transaction_mode": "IMMEDIATE"},
            "ATOMIC_REQUESTS": False,
        }
    }
elif database_url.scheme in {"postgres", "postgresql"}:
    database_query = parse_qs(database_url.query)
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": unquote(database_url.path.lstrip("/")),
            "USER": unquote(database_url.username or ""),
            "PASSWORD": unquote(database_url.password or ""),
            "HOST": database_url.hostname or "127.0.0.1",
            "PORT": database_url.port or 5432,
            "CONN_MAX_AGE": 60,
            "ATOMIC_REQUESTS": False,
            "OPTIONS": {"options": "-c lock_timeout=5000 -c statement_timeout=30000"},
        }
    }
    for option in ["sslmode", "sslrootcert", "sslcert", "sslkey"]:
        if option in database_query:
            DATABASES["default"]["OPTIONS"][option] = database_query[option][-1]
else:
    raise RuntimeError("DATABASE_URL must use sqlite or postgresql.")
AUTH_USER_MODEL = "identity.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
PRIVATE_MEDIA_ROOT = Path(os.getenv("PRIVATE_MEDIA_ROOT", BASE_DIR / "private-media"))
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_FAILURE_VIEW = "apps.common.errors.csrf_failure"
FRONTEND_ORIGINS = [v for v in os.getenv("FRONTEND_ORIGINS", "").split(",") if v]
CSRF_TRUSTED_ORIGINS = FRONTEND_ORIGINS
CORS_ALLOWED_ORIGINS = FRONTEND_ORIGINS
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOW_HEADERS = [
    "accept",
    "authorization",
    "content-type",
    "user-agent",
    "x-csrftoken",
    "x-request-id",
    "idempotency-key",
    "if-match",
]
CORS_EXPOSE_HEADERS = ["X-Request-Id", "ETag", "Content-Disposition"]
MFA_REQUIRED = os.getenv("MFA_REQUIRED", "false").lower() == "true"
SESSION_COOKIE_AGE = 8 * 60 * 60
DATA_UPLOAD_MAX_MEMORY_SIZE = 12 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 2 * 1024 * 1024
MAILERS = {"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}}
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "noreply@localhost")
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", "redis://127.0.0.1:6388/0")
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BEAT_SCHEDULE = {
    "outbox": {"task": "apps.integrations.tasks.drain_outbox", "schedule": 10.0},
    "reservations": {"task": "apps.inventory.tasks.expire_reservations", "schedule": 60.0},
}
CLAMAV_HOST = os.getenv("CLAMAV_HOST", "")
CLAMAV_PORT = int(os.getenv("CLAMAV_PORT", "3310"))
EVIDENCE_SIGNING_PROVIDER = os.getenv("EVIDENCE_SIGNING_PROVIDER", "disabled")
EVIDENCE_KMS_KEY_ID = os.getenv("EVIDENCE_KMS_KEY_ID", "")
EVIDENCE_LOCAL_KEY = os.getenv("EVIDENCE_LOCAL_KEY", "")
PRIVATE_STORAGE_BACKEND = os.getenv("PRIVATE_STORAGE_BACKEND", "local")
S3_PRIVATE_BUCKET = os.getenv("S3_PRIVATE_BUCKET", "")
S3_KMS_KEY_ID = os.getenv("S3_KMS_KEY_ID", "")
DEPLOYMENT_ENV = "local"
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "apps.common.middleware.JSONFormatter"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "json"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
