from django.http import JsonResponse


class DomainError(Exception):
    def __init__(self, code, message, status=409, fields=None):
        self.code = code
        self.message = message
        self.status = status
        self.fields = fields or {}
        super().__init__(message)


def error_body(request, code, message, fields=None):
    return {
        "code": code,
        "message": message,
        "field_errors": fields or {},
        "request_id": getattr(request, "request_id", ""),
    }


def csrf_failure(request, reason=""):
    return JsonResponse(
        error_body(request, "csrf_failed", "Valid CSRF credentials are required."), status=403
    )
