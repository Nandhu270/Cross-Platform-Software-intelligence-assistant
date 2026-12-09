"""Request correlation ID, structured HTTP logging, latency metrics, and security denial auditing."""

import logging
import time
import uuid

from apps.operations.models import AuditOutcome
from apps.operations.services.audit_service import record_audit_event
from apps.operations.services.monitoring_service import METRICS_COLLECTOR

http_logger = logging.getLogger("apps.operations")


class RequestObservabilityMiddleware:
    """Attach X-Request-ID, track response latency/errors, and log access-denied attempts."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = request.META.get("HTTP_X_REQUEST_ID") or uuid.uuid4().hex[:16]
        request.request_id = request_id
        start = time.perf_counter()

        response = self.get_response(request)
        duration_ms = (time.perf_counter() - start) * 1000.0
        response["X-Request-ID"] = request_id

        METRICS_COLLECTOR.record(
            method=request.method,
            path=request.path,
            status_code=response.status_code,
            duration_ms=duration_ms,
        )

        http_logger.info(
            "req_id=%s method=%s path=%s status=%s duration_ms=%.2f",
            request_id,
            request.method,
            request.path,
            response.status_code,
            duration_ms,
        )

        if response.status_code == 403 and getattr(request, "user", None) and request.user.is_authenticated:
            record_audit_event(
                action="security.access_denied",
                outcome=AuditOutcome.DENIED,
                actor=request.user,
                resource_type="endpoint",
                resource_id=request.path[:64],
                request=request,
                request_id=request_id,
                details={"method": request.method, "path": request.path},
            )

        return response
