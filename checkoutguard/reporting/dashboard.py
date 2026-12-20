"""Static HTML QA dashboard & companion JSON data bundle generator + CLI.

Guardrails:
- Input JSON reports are strictly validated against ``ReadinessReport`` (``extra="forbid"``
  and opaque ``FT-XX`` regexes), rejecting any payload containing ``.private/`` fields.
- Jinja2 HTML environment forces ``autoescape=True`` so every dynamic string in HTML tables,
  attributes, and inline ``<svg>`` ``<title>`` / ``<text>`` elements is escaped against XSS.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from pydantic import ValidationError

from readiness.models import ReadinessReport
from readiness.store import ReadinessHistoryStore
from reporting.trends import DashboardPayload, build_dashboard_payload

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


class DashboardGenerationError(ValueError):
    """Raised when input report JSON or history DB cannot produce a valid dashboard."""


def _short_label(value: object, max_chars: int = 14) -> str:
    """Truncate label as a plain ``str`` (never ``Markup``) so Jinja2 autoescapes it."""
    text = str(value).strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1] + "…"


def _create_html_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=True,
        keep_trailing_newline=True,
    )
    env.filters["short_label"] = _short_label
    return env


def load_report_from_json_text(raw_json: str, *, source_label: str = "<memory>") -> ReadinessReport:
    """Parse and strictly validate a ``ReadinessReport`` JSON string."""
    if not raw_json.strip():
        raise DashboardGenerationError(f"Empty readiness report JSON in {source_label}.")
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise DashboardGenerationError(
            f"Malformed readiness report JSON in {source_label}: {exc}"
        ) from exc
    if not isinstance(parsed, dict):
        raise DashboardGenerationError(
            f"Readiness report JSON root must be an object in {source_label}."
        )
    try:
        return ReadinessReport.model_validate(parsed)
    except ValidationError as exc:
        raise DashboardGenerationError(
            f"Invalid or non-opaque readiness report schema in {source_label}: {exc}"
        ) from exc


def load_report_from_json_file(report_json_path: Path) -> ReadinessReport:
    """Read and validate ``readiness_report.json`` from disk."""
    label = report_json_path.as_posix()
    if not report_json_path.is_file():
        raise DashboardGenerationError(f"Missing readiness report JSON file: {label}")
    try:
        raw_text = report_json_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DashboardGenerationError(
            f"Unreadable readiness report JSON file {label}: {exc}"
        ) from exc
    return load_report_from_json_text(raw_text, source_label=label)


def render_dashboard_html(payload: DashboardPayload) -> str:
    """Render ``payload`` into a self-contained static HTML document."""
    env = _create_html_env()
    template = env.get_template("dashboard.html.j2")
    return template.render(payload=payload).rstrip() + "\n"


def render_dashboard_data_json(payload: DashboardPayload) -> str:
    """Serialize ``payload`` into a deterministic companion ``dashboard_data.json`` string."""
    return json.dumps(payload.model_dump(mode="json"), indent=2) + "\n"


def write_dashboard_artifacts(
    report: ReadinessReport,
    *,
    history_store: ReadinessHistoryStore | None = None,
    history_limit: int = 20,
    html_out_path: Path | None = None,
    data_json_out_path: Path | None = None,
) -> DashboardPayload:
    """Build ``DashboardPayload`` and write static HTML and/or companion JSON bundle."""
    payload = build_dashboard_payload(
        report,
        history_store=history_store,
        history_limit=history_limit,
    )
    if html_out_path is not None:
        html_out_path.parent.mkdir(parents=True, exist_ok=True)
        html_out_path.write_text(render_dashboard_html(payload), encoding="utf-8")
    if data_json_out_path is not None:
        data_json_out_path.parent.mkdir(parents=True, exist_ok=True)
        data_json_out_path.write_text(render_dashboard_data_json(payload), encoding="utf-8")
    return payload


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Generate CheckoutGuard static HTML QA dashboard and companion JSON bundle "
            "(strictly opaque FT-XX fault IDs)."
        )
    )
    parser.add_argument(
        "--report-json",
        type=Path,
        default=None,
        help="Path to readiness_report.json (optional if --history-db contains runs).",
    )
    parser.add_argument(
        "--history-db",
        type=Path,
        default=None,
        help="Optional SQLite history DB path for multi-run trend charts and fault heatmaps.",
    )
    parser.add_argument(
        "--history-limit",
        type=int,
        default=20,
        help="Maximum number of recent runs to include in trend views (default: 20).",
    )
    parser.add_argument(
        "--html-out",
        type=Path,
        required=True,
        help="Output path for the static HTML dashboard (e.g. reports/dashboard/index.html).",
    )
    parser.add_argument(
        "--data-json-out",
        type=Path,
        default=None,
        help="Optional output path for companion dashboard_data.json.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    if args.report_json is None and args.history_db is None:
        print(
            "Dashboard Error: Provide at least one of --report-json or --history-db.",
            file=sys.stderr,
        )
        return 1

    if args.history_limit < 0:
        print("Dashboard Error: --history-limit must be >= 0.", file=sys.stderr)
        return 1

    try:
        history_store: ReadinessHistoryStore | None = None
        if args.history_db is not None:
            if args.report_json is None and not args.history_db.is_file():
                raise DashboardGenerationError(
                    f"History DB does not exist: {args.history_db.as_posix()}"
                )
            if args.history_db.is_file():
                history_store = ReadinessHistoryStore(args.history_db)

        if args.report_json is not None:
            report = load_report_from_json_file(args.report_json)
        else:
            assert history_store is not None
            latest_json = history_store.get_latest_report_json()
            if latest_json is None:
                raise DashboardGenerationError(
                    f"No runs recorded in history DB: {args.history_db.as_posix()}"
                )
            report = load_report_from_json_text(
                latest_json,
                source_label=f"{args.history_db.as_posix()}::latest",
            )

        payload = write_dashboard_artifacts(
            report,
            history_store=history_store,
            history_limit=args.history_limit,
            html_out_path=args.html_out,
            data_json_out_path=args.data_json_out,
        )
    except (DashboardGenerationError, OSError, ValueError) as exc:
        print(f"Dashboard Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Dashboard generated: {args.html_out.as_posix()} | "
        f"run_id={report.run_id} | verdict={report.verdict} | "
        f"trend_runs={payload.trend_summary.runs_count}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
