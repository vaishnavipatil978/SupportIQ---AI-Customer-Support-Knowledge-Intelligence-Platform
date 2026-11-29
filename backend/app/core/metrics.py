"""Prometheus metrics. Call sites use these objects, so an OpenTelemetry exporter can
be added later by swapping the backend without touching business code."""

from prometheus_client import Counter, Histogram

HTTP_REQUESTS_TOTAL = Counter(
    "supportiq_http_requests_total",
    "HTTP requests handled",
    ["method", "route", "status"],
)

HTTP_REQUEST_DURATION = Histogram(
    "supportiq_http_request_duration_seconds",
    "HTTP request latency in seconds",
    ["method", "route"],
)

HTTP_ERRORS_TOTAL = Counter(
    "supportiq_http_errors_total",
    "Error responses by public error code",
    ["code"],
)
