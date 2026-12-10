"""Cookie and CSRF helpers for HttpOnly refresh token transport."""

from django.conf import settings
from django.middleware.csrf import CsrfViewMiddleware, get_token
from rest_framework import status

from config.exceptions import ServiceError


class _CSRFCheck(CsrfViewMiddleware):
    """CsrfViewMiddleware subclass returning rejection reason instead of HttpResponse."""

    def _reject(self, request, reason):
        return reason


def enforce_csrf(request) -> None:
    """Validate CSRF token on cookie-backed endpoints such as refresh and logout."""
    check = _CSRFCheck(lambda req: None)
    check.process_request(request)
    reason = check.process_view(request, None, (), {})
    if reason:
        raise ServiceError(
            message=f"CSRF verification failed: {reason}",
            code="csrf_failed",
            status_code=status.HTTP_403_FORBIDDEN,
        )


def ensure_csrf(request) -> str:
    """Ensure a CSRF token is generated and return its value."""
    return get_token(request)


def get_refresh_cookie(request) -> str | None:
    """Read the refresh token from the HttpOnly cookie."""
    return request.COOKIES.get(settings.JWT_REFRESH_COOKIE_NAME)


def set_refresh_cookie(response, refresh_token: str, *, max_age: int | None = None) -> None:
    """Attach the refresh token as an HttpOnly cookie on the response."""
    resolved_max_age = (
        max(1, int(max_age))
        if max_age is not None
        else int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds())
    )
    response.set_cookie(
        key=settings.JWT_REFRESH_COOKIE_NAME,
        value=refresh_token,
        max_age=resolved_max_age,
        httponly=True,
        secure=settings.JWT_REFRESH_COOKIE_SECURE,
        samesite=settings.JWT_REFRESH_COOKIE_SAMESITE,
        path=settings.JWT_REFRESH_COOKIE_PATH,
    )


def clear_refresh_cookie(response) -> None:
    """Expire the HttpOnly refresh token cookie on the response."""
    response.delete_cookie(
        key=settings.JWT_REFRESH_COOKIE_NAME,
        path=settings.JWT_REFRESH_COOKIE_PATH,
        samesite=settings.JWT_REFRESH_COOKIE_SAMESITE,
    )
