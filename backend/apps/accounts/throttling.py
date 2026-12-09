"""DRF throttle classes for authentication endpoints."""

from rest_framework.throttling import AnonRateThrottle


class LoginRateThrottle(AnonRateThrottle):
    """Rate limit anonymous login attempts to mitigate brute-force attacks."""

    scope = "login"


class PasswordResetRateThrottle(AnonRateThrottle):
    """Rate limit anonymous password reset requests."""

    scope = "password_reset"
