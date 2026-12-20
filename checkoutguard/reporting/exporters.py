"""Deterministic JSON and Markdown report exporters for ``ReadinessReport``.

Reports serialize strictly from ``ReadinessReport`` (opaque ``FT-XX`` IDs only) and never
read or join ``.private/`` answer-key files.
"""

import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from readiness.models import ReadinessReport

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def _sanitize_markdown_cell(value: object) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ")
    return text.replace("|", "\\|").strip()


def _create_markdown_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=False,
        trim_blocks=False,
        lstrip_blocks=False,
        keep_trailing_newline=True,
    )
    env.filters["md_cell"] = _sanitize_markdown_cell
    return env


def render_readiness_json(report: ReadinessReport) -> str:
    """Serialize ``report`` to deterministic, newline-terminated UTF-8 JSON."""
    payload = report.model_dump(mode="json")
    return json.dumps(payload, indent=2) + "\n"


def render_readiness_markdown(report: ReadinessReport) -> str:
    """Render ``report`` using ``templates/readiness_report.md.j2``."""
    env = _create_markdown_env()
    template = env.get_template("readiness_report.md.j2")
    rendered = template.render(report=report)
    return rendered.rstrip() + "\n"


def write_readiness_reports(
    report: ReadinessReport,
    *,
    json_out_path: Path | None = None,
    md_out_path: Path | None = None,
) -> None:
    """Write JSON and/or Markdown readiness artifacts, creating parent directories cleanly."""
    if json_out_path is not None:
        json_out_path.parent.mkdir(parents=True, exist_ok=True)
        json_out_path.write_text(render_readiness_json(report), encoding="utf-8")
    if md_out_path is not None:
        md_out_path.parent.mkdir(parents=True, exist_ok=True)
        md_out_path.write_text(render_readiness_markdown(report), encoding="utf-8")
