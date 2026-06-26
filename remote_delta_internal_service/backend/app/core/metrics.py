"""Small in-process HTTP metrics for the single-node MVP deployment."""

from __future__ import annotations

from copy import deepcopy
from threading import Lock
from typing import Any

from app.core.timezone import serialize_beijing_dt, beijing_now


class HttpMetricsRegistry:
    """Collect minimal request, status, and latency counters in memory."""

    def __init__(self) -> None:
        self._lock = Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._started_at = beijing_now()
            self._total_requests = 0
            self._success_requests = 0
            self._error_requests = 0
            self._total_latency_ms = 0.0
            self._max_latency_ms = 0.0
            self._status_counts: dict[str, int] = {}
            self._route_counts: dict[str, int] = {}

    def record(self, *, method: str, route: str, status_code: int, latency_ms: float) -> None:
        route_key = f'{method.upper()} {route or "unknown"}'
        status_key = str(status_code)
        with self._lock:
            self._total_requests += 1
            if 200 <= status_code < 500:
                self._success_requests += 1
            else:
                self._error_requests += 1
            self._total_latency_ms += max(0.0, latency_ms)
            self._max_latency_ms = max(self._max_latency_ms, latency_ms)
            self._status_counts[status_key] = self._status_counts.get(status_key, 0) + 1
            self._route_counts[route_key] = self._route_counts.get(route_key, 0) + 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            total_requests = self._total_requests
            avg_latency_ms = self._total_latency_ms / total_requests if total_requests else 0.0
            success_rate = self._success_requests / total_requests if total_requests else 0.0
            return {
                'started_at': serialize_beijing_dt(self._started_at),
                'total_requests': total_requests,
                'success_requests': self._success_requests,
                'error_requests': self._error_requests,
                'success_rate': round(success_rate, 6),
                'avg_latency_ms': round(avg_latency_ms, 3),
                'max_latency_ms': round(self._max_latency_ms, 3),
                'status_counts': deepcopy(self._status_counts),
                'route_counts': deepcopy(self._route_counts),
            }


http_metrics = HttpMetricsRegistry()
