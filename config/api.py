import logging

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, IntegrityError, connection
from ninja import NinjaAPI, Status
from ninja.errors import HttpError, ValidationError
from ninja.security import django_auth

from apps.accounting.api import router as accounting_router
from apps.audit.services import failed_attempt
from apps.catalog.api import router as catalog_router
from apps.common.errors import DomainError, error_body
from apps.documents.api import router as document_router
from apps.identity.api import router as identity_router
from apps.integrations.api import router as integration_router
from apps.inventory.api import router as inventory_router
from apps.organizations.api import router as organization_router
from apps.reporting.api import router as reporting_router
from apps.taxation.api import router as tax_router


class VersityAPI(NinjaAPI):
    def get_openapi_schema(self, *args, **kwargs):
        schema = super().get_openapi_schema(*args, **kwargs)
        schema.setdefault("components", {}).setdefault("schemas", {})["APIError"] = {
            "type": "object",
            "required": ["code", "message", "field_errors", "request_id"],
            "properties": {
                "code": {"type": "string"},
                "message": {"type": "string"},
                "field_errors": {"type": "object", "additionalProperties": True},
                "request_id": {"type": "string"},
            },
        }
        for path, operations in schema["paths"].items():
            for method, operation in operations.items():
                if not isinstance(operation, dict):
                    continue
                parameters = operation.setdefault("parameters", [])
                for status in [401, 403, 404, 409, 412, 422, 428, 429, 500, 503]:
                    operation.setdefault("responses", {}).setdefault(
                        str(status),
                        {
                            "description": "Structured API error",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/APIError"}
                                }
                            },
                        },
                    )
                parameters.append(
                    {
                        "in": "header",
                        "name": "X-Request-Id",
                        "required": False,
                        "schema": {"type": "string", "maxLength": 64},
                    }
                )
                if method in {"post", "put", "patch", "delete"}:
                    parameters.append(
                        {
                            "in": "header",
                            "name": "X-CSRFToken",
                            "required": True,
                            "schema": {"type": "string"},
                        }
                    )
                    if "/orgs/{" in path:
                        parameters.append(
                            {
                                "in": "header",
                                "name": "Idempotency-Key",
                                "required": True,
                                "schema": {"type": "string", "maxLength": 128},
                            }
                        )
                    if (
                        method == "put"
                        and "/documents/{" in path
                        or "/documents/{" in path
                        and path.endswith("/actions")
                        or "{document_id}" in path
                        and any(
                            path.endswith(f"/{action}")
                            for action in ["submit", "approve", "cancel"]
                        )
                    ):
                        parameters.append(
                            {
                                "in": "header",
                                "name": "If-Match",
                                "required": True,
                                "schema": {"type": "string", "example": '"1"'},
                            }
                        )
        return schema


api = VersityAPI(
    title="Versity Stock API",
    version="1.0.0",
    auth=django_auth,
    description="Nigeria/NGN inventory and accounting API. Organization IDs are explicit in every tenant URL. Monetary totals are integer kobo; quantities and unit prices are decimal strings. Prepare, submit, approve, then post financial documents.",
    docs_url="/docs" if settings.DEBUG else None,
    openapi_url="/openapi.json" if settings.DEBUG else None,
)


@api.exception_handler(DomainError)
def domain_error(request, exc):
    failed_attempt(request, exc.code)
    return api.create_response(
        request, error_body(request, exc.code, exc.message, exc.fields), status=exc.status
    )


@api.exception_handler(ValidationError)
def schema_error(request, exc):
    details = [
        {"field": ".".join(map(str, item["loc"])), "message": item["msg"]} for item in exc.errors
    ]
    return api.create_response(
        request,
        error_body(request, "validation_error", "Request validation failed.", {"errors": details}),
        status=422,
    )


@api.exception_handler(HttpError)
def http_error(request, exc):
    return api.create_response(
        request,
        error_body(
            request, "unauthenticated" if exc.status_code == 401 else "http_error", str(exc)
        ),
        status=exc.status_code,
    )


@api.exception_handler(ObjectDoesNotExist)
def missing(request, exc):
    return api.create_response(
        request, error_body(request, "not_found", "Resource not found."), status=404
    )


@api.exception_handler(DatabaseError)
def database_error(request, exc):
    code = getattr(exc.__cause__, "sqlstate", "")
    logging.getLogger("versity.database").error(
        "database_error type=%s sqlstate=%s request_id=%s",
        type(exc).__name__,
        code,
        request.request_id,
    )
    status = 409 if isinstance(exc, IntegrityError) or code in {"40P01", "55P03", "40001"} else 503
    return api.create_response(
        request,
        error_body(
            request,
            "database_conflict" if status == 409 else "database_unavailable",
            "The transaction could not complete; verify the request or retry.",
        ),
        status=status,
    )


@api.exception_handler(Exception)
def unexpected_error(request, exc):
    logging.getLogger("versity.errors").error(
        "unexpected_error type=%s request_id=%s", type(exc).__name__, request.request_id
    )
    return api.create_response(
        request,
        error_body(request, "internal_error", "The request could not be completed."),
        status=500,
    )


@api.get("/health/live", auth=None, response=dict, tags=["Health"])
def live(request):
    return {"status": "ok", "service": "versity-stock", "version": "0.1.0"}


@api.get("/health/ready", auth=None, response={200: dict, 503: dict}, tags=["Health"])
def ready(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        from apps.common.checks import database_integrity_ready

        if not database_integrity_ready():
            return Status(503, {"status": "unavailable"})
    except DatabaseError:
        return Status(503, {"status": "unavailable"})
    return Status(200, {"status": "ready"})


api.add_router("/auth", identity_router)
api.add_router("/orgs", organization_router)
api.add_router("/orgs/{org_id}", catalog_router)
api.add_router("/orgs/{org_id}", document_router)
api.add_router("/orgs/{org_id}", inventory_router)
api.add_router("/orgs/{org_id}", accounting_router)
api.add_router("/orgs/{org_id}", tax_router)
api.add_router("/orgs/{org_id}", reporting_router)
api.add_router("/orgs/{org_id}", integration_router)
