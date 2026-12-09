"""Consistent API exception handling and domain exception primitives."""

from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.views import exception_handler


class ServiceError(APIException):
    """Domain-level error raised by service modules and serialized cleanly."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_detail = "A service error occurred."
    default_code = "service_error"

    def __init__(self, message: str, code: str = "service_error", status_code: int = 400, details=None):
        self.status_code = status_code
        self.error_code = code
        self.error_details = details
        super().__init__(detail=message, code=code)


def _extract_message_and_details(data):
    """Normalize DRF error payloads into a concise message and optional field details."""
    if isinstance(data, dict):
        if "detail" in data and len(data) == 1:
            return str(data["detail"]), None
        non_field = data.get("non_field_errors")
        if non_field:
            msg = str(non_field[0]) if isinstance(non_field, list) else str(non_field)
            return msg, data
        for field, value in data.items():
            if isinstance(value, list) and value:
                return f"{field}: {value[0]}", data
            if isinstance(value, str):
                return f"{field}: {value}", data
        return "Validation failed.", data
    if isinstance(data, list) and data:
        return str(data[0]), data
    return str(data), None


def custom_exception_handler(exc, context):
    """Wrap all DRF error responses in a uniform {error: {code, message, details}} envelope."""
    response = exception_handler(exc, context)
    if response is None:
        return None

    if isinstance(exc, ServiceError):
        payload = {
            "error": {
                "code": exc.error_code,
                "message": str(exc.detail),
                "details": exc.error_details,
            }
        }
        response.data = payload
        return response

    code = getattr(exc, "default_code", "error")
    if hasattr(exc, "get_codes"):
        raw_codes = exc.get_codes()
        if isinstance(raw_codes, str):
            code = raw_codes

    message, details = _extract_message_and_details(response.data)
    response.data = {
        "error": {
            "code": code,
            "message": message,
            "details": details,
        }
    }
    return response
