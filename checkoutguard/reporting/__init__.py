"""CheckoutGuard QA report and static HTML dashboard exporters."""

from reporting.dashboard import (
    DashboardGenerationError,
    load_report_from_json_file,
    render_dashboard_data_json,
    render_dashboard_html,
    write_dashboard_artifacts,
)
from reporting.exporters import (
    render_readiness_json,
    render_readiness_markdown,
    write_readiness_reports,
)
from reporting.trends import DashboardPayload, TrendSummary, build_dashboard_payload

__all__ = [
    "DashboardGenerationError",
    "DashboardPayload",
    "TrendSummary",
    "build_dashboard_payload",
    "load_report_from_json_file",
    "render_dashboard_data_json",
    "render_dashboard_html",
    "render_readiness_json",
    "render_readiness_markdown",
    "write_dashboard_artifacts",
    "write_readiness_reports",
]
