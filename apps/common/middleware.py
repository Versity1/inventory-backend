import json
import logging
import re
import uuid

from django.middleware.csrf import CsrfViewMiddleware


class RequestIDMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        candidate = request.headers.get("X-Request-Id", "")
        request.request_id = (
            candidate if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", candidate) else uuid.uuid4().hex
        )
        response = self.get_response(request)
        response["X-Request-Id"] = request.request_id
        return response


class APICSRFMiddleware:
    """Protect even anonymous Ninja login routes and csrf_exempt wrappers."""

    def __init__(self, get_response):
        self.get_response = get_response
        self.csrf = CsrfViewMiddleware(get_response)

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.path.startswith("/api/"):
            return self.csrf.process_view(request, lambda request: None, (), {})
        return None


class JSONFormatter(logging.Formatter):
    def format(self, record):
        result = {"level": record.levelname, "logger": record.name, "message": record.getMessage()}
        if record.exc_info:
            result["exception"] = self.formatException(record.exc_info)
        return json.dumps(result)
