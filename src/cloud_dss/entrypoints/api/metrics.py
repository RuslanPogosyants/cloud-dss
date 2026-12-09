"""Prometheus operational metrics for Cloud-DSS HTTP API and solver."""

from __future__ import annotations

from typing import Final

from prometheus_client import Counter
from prometheus_client import Histogram

HTTP_REQUESTS_TOTAL: Final[Counter] = Counter(
    "cloud_dss_http_requests_total",
    "Total HTTP requests served by Cloud-DSS API",
    ["method", "path", "status"],
)

OPTIMIZATION_RUNS_TOTAL: Final[Counter] = Counter(
    "cloud_dss_optimization_runs_total",
    "Total optimization runs executed by mode and status",
    ["mode", "status"],
)

SOLVER_DURATION_SECONDS: Final[Histogram] = Histogram(
    "cloud_dss_solver_duration_seconds",
    "MILP solver execution duration in seconds",
    ["mode"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 15.0),
)
