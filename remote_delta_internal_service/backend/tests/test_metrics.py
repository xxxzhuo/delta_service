from __future__ import annotations

from app.core.metrics import HttpMetricsRegistry


def test_http_metrics_registry_records_counts_and_latency() -> None:
    registry = HttpMetricsRegistry()

    registry.record(method='GET', route='/health', status_code=200, latency_ms=10.5)
    registry.record(method='POST', route='/api/foo', status_code=500, latency_ms=20.0)

    snapshot = registry.snapshot()
    assert snapshot['total_requests'] == 2
    assert snapshot['success_requests'] == 1
    assert snapshot['error_requests'] == 1
    assert snapshot['success_rate'] == 0.5
    assert snapshot['avg_latency_ms'] == 15.25
    assert snapshot['max_latency_ms'] == 20.0
    assert snapshot['status_counts'] == {'200': 1, '500': 1}
    assert snapshot['route_counts'] == {'GET /health': 1, 'POST /api/foo': 1}
