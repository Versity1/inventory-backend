import os

from .base import *  # noqa: F403

SECRET_KEY = os.getenv(
    "DJANGO_SECRET_KEY",
    "django-insecure-99v#4x#a8l93=m+176)3o(f1(k656k952g-o57q+k3!c53q%f6",
)

render_host = os.getenv("RENDER_EXTERNAL_HOSTNAME", "")
env_hosts = [v.strip() for v in os.getenv("DJANGO_ALLOWED_HOSTS", "").split(",") if v.strip()]
ALLOWED_HOSTS = env_hosts or ([render_host, "*"] if render_host else ["*"])

SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "true").lower() == "true"
CSRF_COOKIE_SECURE = os.getenv("CSRF_COOKIE_SECURE", "true").lower() == "true"
SESSION_COOKIE_SAMESITE = "None" if SESSION_COOKIE_SECURE else "Lax"
CSRF_COOKIE_SAMESITE = "None" if CSRF_COOKIE_SECURE else "Lax"

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = os.getenv("SECURE_SSL_REDIRECT", "false").lower() == "true"
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "SAMEORIGIN"

if not FRONTEND_ORIGINS:  # noqa: F405
    CORS_ALLOW_ALL_ORIGINS = True
    CSRF_TRUSTED_ORIGINS = [
        "https://*.vercel.app",
        "https://*.onrender.com",
        *(["https://" + render_host] if render_host else []),
        "http://localhost:5173",
    ]

MFA_REQUIRED = os.getenv("MFA_REQUIRED", "false").lower() == "true"
DEBUG = os.getenv("DJANGO_DEBUG", "false").lower() == "true"
DEPLOYMENT_ENV = "production"
MAILERS = {
    "default": {
        "BACKEND": "django.core.mail.backends.smtp.EmailBackend",
        "OPTIONS": {
            "host": os.getenv("SMTP_HOST", ""),
            "port": int(os.getenv("SMTP_PORT", "587")),
            "username": os.getenv("SMTP_USERNAME", ""),
            "password": os.getenv("SMTP_PASSWORD", ""),
            "use_ssl": os.getenv("SMTP_USE_SSL", "false").lower() == "true",
            "use_tls": os.getenv("SMTP_USE_TLS", "true").lower() == "true",
            "timeout": 15,
        },
    }
}
