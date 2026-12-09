"""Lightweight in-process monitoring metrics collector and live dependency readiness checks."""

import threading
import time
from collections import deque

from django.conf import settings
from django.db import connection

from core.storage.factory import get_storage_backend


class MetricsCollector:
    """Thread-safe bounded HTTP latency and error-rate tracker."""

    def __init__(self, max_samples: int = 1000) -> None:
        self._lock = threading.Lock()
        self._started_at = time.time()
        self._total_requests = 0
        self._error_4xx = 0
        self._error_5xx = 0
        self._latencies_ms: deque[float] = deque(maxlen=max_samples)
        self._routes: dict[str, dict] = {}

    def record(self, *, method: str, path: str, status_code: int, duration_ms: float) -> None:
        key = f"{method.upper()} {path}"
        with self._lock:
            self._total_requests += 1
            if 400 <= status_code < 500:
                self._error_4xx += 1
            elif status_code >= 500:
                self._error_5xx += 1
            self._latencies_ms.append(duration_ms)

            route_stats = self._routes.setdefault(
                key, {"count": 0, "errors": 0, "avg_ms": 0.0}
            )
            prev_n = route_stats["count"]
            route_stats["count"] = prev_n + 1
            if status_code >= 400:
                route_stats["errors"] += 1
            route_stats["avg_ms"] = round(
                ((route_stats["avg_ms"] * prev_n) + duration_ms) / (prev_n + 1), 2
            )

    def snapshot(self) -> dict:
        with self._lock:
            samples = sorted(self._latencies_ms)
            total = self._total_requests
            err_total = self._error_4xx + self._error_5xx
            avg_ms = round(sum(samples) / len(samples), 2) if samples else 0.0
            p95_idx = int(len(samples) * 0.95) - 1 if samples else 0
            p95_ms = round(samples[max(0, min(p95_idx, len(samples) - 1))], 2) if samples else 0.0
            max_ms = round(samples[-1], 2) if samples else 0.0
            return {
                "uptime_seconds": round(time.time() - self._started_at, 2),
                "total_requests": total,
                "error_4xx": self._error_4xx,
                "error_5xx": self._error_5xx,
                "error_rate_percent": round((err_total / total) * 100.0, 2) if total else 0.0,
                "server_error_rate_percent": (
                    round((self._error_5xx / total) * 100.0, 2) if total else 0.0
                ),
                "latency_ms": {"avg": avg_ms, "p95": p95_ms, "max": max_ms},
                "top_routes": dict(list(self._routes.items())[:25]),
            }

    def reset(self) -> None:
        with self._lock:
            self._started_at = time.time()
            self._total_requests = 0
            self._error_4xx = 0
            self._error_5xx = 0
            self._latencies_ms.clear()
            self._routes.clear()


METRICS_COLLECTOR = MetricsCollector()


def get_system_readiness_report() -> dict:
    """Verify relational DB, local storage, and external AI/vector configuration without exposing secrets."""
    db_ok = False
    db_latency_ms = None
    db_error = ""
    t0 = time.perf_counter()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        db_ok = True
        db_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    except Exception as exc:
        db_error = str(exc)

    storage_ok = False
    storage_error = ""
    try:
        backend = get_storage_backend(
            backend_name=settings.STORAGE_BACKEND,
            local_root=settings.LOCAL_STORAGE_ROOT,
        )
        key = "_ops_health/probe.txt"
        backend.save(key, b"ok")
        storage_ok = backend.exists(key)
        backend.delete(key)
    except Exception as exc:
        storage_error = str(exc)

    return {
        "status": "ready" if (db_ok and storage_ok) else "degraded",
        "database": {
            "ok": db_ok,
            "engine": connection.settings_dict.get("ENGINE", ""),
            "latency_ms": db_latency_ms,
            "error": db_error,
        },
        "storage": {
            "ok": storage_ok,
            "backend": settings.STORAGE_BACKEND,
            "error": storage_error,
        },
        "integrations": {
            "qdrant_configured": bool(getattr(settings, "QDRANT_URL", "")),
            "qdrant_collection": getattr(settings, "QDRANT_COLLECTION_NAME", ""),
            "embedding_configured": bool(
                getattr(settings, "EMBEDDING_API_KEY", "")
                and getattr(settings, "CLOUDFLARE_ACCOUNT_ID", "")
            ),
            "embedding_model": getattr(settings, "EMBEDDING_MODEL", ""),
            "llm_configured": bool(
                getattr(settings, "GROQ_API_KEY", "") and getattr(settings, "GROQ_MODEL", "")
            ),
            "llm_model": getattr(settings, "GROQ_MODEL", ""),
        },
    }
