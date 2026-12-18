from django.conf import settings
from django.core.checks import Tags, register
from django.db import connection


@register(Tags.security, deploy=True)
def production_services(app_configs, **kwargs):
    return []


def database_integrity_ready():
    if settings.DEPLOYMENT_ENV != "production":
        return True
    if connection.vendor == "sqlite":
        return True
    return False
