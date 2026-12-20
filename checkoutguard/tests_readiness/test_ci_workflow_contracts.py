"""Contract and pipeline simulation tests for M9 GitHub Actions workflows."""

import json
from pathlib import Path

from readiness.engine import _build_arg_parser as build_engine_parser
from readiness.engine import main as engine_main
from reporting.dashboard import _build_arg_parser as build_dashboard_parser
from reporting.dashboard import main as dashboard_main
from tools.fault_matrix import compute_app_tree_digest

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
CI_WORKFLOW_PATH = WORKFLOWS_DIR / "checkoutguard-ci.yml"
FAULT_WORKFLOW_PATH = WORKFLOWS_DIR / "checkoutguard-fault-matrix.yml"


def _write_single_suite_xml(path: Path, *, suite: str, area: str, flow: str) -> Path:
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
    <testsuite name="pytest" tests="1" errors="0">
      <testcase classname="tests.{suite}.test_{suite}_gate" name="test_{suite}_ok" time="0.03">
        <properties>
          <property name="suite" value="{suite}"/>
          <property name="severity" value="blocker"/>
          <property name="area" value="{area}"/>
          <property name="flow" value="{flow}"/>
        </properties>
      </testcase>
    </testsuite>
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(xml, encoding="utf-8")
    return path


def _write_opaque_fault_summary(path: Path) -> Path:
    payload = {
        "generated_at_utc": "2026-12-20T14:00:00+00:00",
        "total_faults": 2,
        "caught_count": 2,
        "escaped_count": 0,
        "unrelated_failure_count": 0,
        "unverified_baseline_count": 0,
        "detection_rate": 1.0,
        "app_tree_unmodified": True,
        "results": [
            {
                "fault_id": "FT-01",
                "classification": "caught",
                "baseline_verified": True,
                "caught_by": ["tests/unit/test_unit_gate.py::test_unit_ok"],
            },
            {
                "fault_id": "FT-04",
                "classification": "caught",
                "baseline_verified": True,
                "caught_by": ["tests/api/test_api_gate.py::test_api_ok"],
            },
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def test_github_actions_workflows_enforce_security_hygiene_and_guardrails() -> None:
    assert CI_WORKFLOW_PATH.is_file()
    assert FAULT_WORKFLOW_PATH.is_file()

    ci_text = CI_WORKFLOW_PATH.read_text(encoding="utf-8")
    fault_text = FAULT_WORKFLOW_PATH.read_text(encoding="utf-8")

    # YAML indentation & least-privilege hygiene
    for wf_name, text in (
        ("checkoutguard-ci.yml", ci_text),
        ("checkoutguard-fault-matrix.yml", fault_text),
    ):
        assert "\t" not in text, f"{wf_name} contains tab characters"
        assert "contents: read" in text
        assert ": write" not in text, f"{wf_name} must not request write permissions"
        assert "test ! -e ../.private" in text
        assert "git diff --exit-code -- app/" in text
        assert "join_answer_key" not in text
        assert "fault_answer_key" not in text

    # Primary CI 4-job topology & guardrails
    for job_id in (
        "lint-and-backend-suites:",
        "playwright-ui-suite:",
        "fault-matrix:",
        "release-readiness-gate:",
    ):
        assert job_id in ci_text

    # Guardrail 1: release-readiness-gate runs with if: always() and enforces upstream + NO_GO exit
    assert "if: always()" in ci_text
    assert "BACKEND_RESULT: ${{ needs.lint-and-backend-suites.result }}" in ci_text
    assert "UI_RESULT: ${{ needs.playwright-ui-suite.result }}" in ci_text
    assert "FAULT_RESULT: ${{ needs.fault-matrix.result }}" in ci_text
    assert '[ "${ENGINE_RC:-1}" != "0" ]' in ci_text
    assert '[ "${DASHBOARD_RC:-1}" != "0" ]' in ci_text
    assert (
        "if: always() && github.event_name == 'push' && github.ref == 'refs/heads/main'" in ci_text
    )

    # Guardrail 2: gh run list / download explicitly scoped to "$GITHUB_REPOSITORY" + fallback
    assert 'gh run list \\\n            --repo "$GITHUB_REPOSITORY"' in ci_text
    assert 'gh run download "$LAST_RUN_ID" \\\n              --repo "$GITHUB_REPOSITORY"' in ci_text
    assert "bootstrapping fresh history DB" in ci_text

    # Deep fault-matrix expression-injection safety: inputs.fault_id passed via env, never raw run
    assert "INPUT_FAULT_ID: ${{ inputs.fault_id }}" in fault_text
    assert "--fault ${{ inputs.fault_id }}" not in fault_text
    assert "^FT-0[1-8]$" in fault_text


def test_ci_cli_flags_match_argparsers_and_simulate_bootstrap_and_nogo_dashboard_carryforward(
    tmp_path: Path,
) -> None:
    digest_before = compute_app_tree_digest()

    # Verify CLI flags used in checkoutguard-ci.yml parse cleanly against live ArgumentParsers
    engine_parser = build_engine_parser()
    parsed_engine = engine_parser.parse_args(
        [
            "--junit-xml",
            "reports/junit/unit.xml",
            "--junit-xml",
            "reports/junit/api.xml",
            "--junit-xml",
            "reports/junit/sql.xml",
            "--junit-xml",
            "reports/junit/ui.xml",
            "--fault-summary",
            "reports/fault_matrix/fault_matrix_summary.json",
            "--history-db",
            "reports/history/readiness_history.sqlite",
            "--run-id",
            "gha-1001-1",
            "--require-fault-matrix",
            "--json-out",
            "reports/readiness/readiness_report.json",
            "--md-out",
            "reports/readiness/readiness_report.md",
        ]
    )
    assert len(parsed_engine.junit_xml_paths) == 4
    assert parsed_engine.require_fault_matrix is True

    dashboard_parser = build_dashboard_parser()
    parsed_dash = dashboard_parser.parse_args(
        [
            "--report-json",
            "reports/readiness/readiness_report.json",
            "--history-db",
            "reports/history/readiness_history.sqlite",
            "--history-limit",
            "20",
            "--html-out",
            "reports/dashboard/index.html",
            "--data-json-out",
            "reports/dashboard/dashboard_data.json",
        ]
    )
    assert parsed_dash.history_limit == 20

    # Simulate CI Run 1 (first-run bootstrap with no pre-existing readiness_history.sqlite)
    junit_dir = tmp_path / "reports" / "junit"
    unit_xml = _write_single_suite_xml(
        junit_dir / "unit.xml", suite="unit", area="pricing", flow="checkout"
    )
    api_xml = _write_single_suite_xml(
        junit_dir / "api.xml", suite="api", area="security", flow="auth"
    )
    sql_xml = _write_single_suite_xml(
        junit_dir / "sql.xml", suite="sql", area="inventory", flow="checkout"
    )
    ui_xml = _write_single_suite_xml(
        junit_dir / "ui.xml", suite="ui", area="storefront", flow="checkout"
    )
    fault_json = _write_opaque_fault_summary(
        tmp_path / "reports" / "fault_matrix" / "fault_matrix_summary.json"
    )
    history_db = tmp_path / "reports" / "history" / "readiness_history.sqlite"
    report_json = tmp_path / "reports" / "readiness" / "readiness_report.json"
    report_md = tmp_path / "reports" / "readiness" / "readiness_report.md"
    dash_html = tmp_path / "reports" / "dashboard" / "index.html"
    dash_data = tmp_path / "reports" / "dashboard" / "dashboard_data.json"

    assert not history_db.exists()
    rc_run1_engine = engine_main(
        [
            "--junit-xml",
            str(unit_xml),
            "--junit-xml",
            str(api_xml),
            "--junit-xml",
            str(sql_xml),
            "--junit-xml",
            str(ui_xml),
            "--fault-summary",
            str(fault_json),
            "--history-db",
            str(history_db),
            "--run-id",
            "gha-1001-1",
            "--timestamp-utc",
            "2026-12-20T14:00:00Z",
            "--require-fault-matrix",
            "--json-out",
            str(report_json),
            "--md-out",
            str(report_md),
        ]
    )
    assert rc_run1_engine == 0
    assert history_db.is_file()

    rc_run1_dash = dashboard_main(
        [
            "--report-json",
            str(report_json),
            "--history-db",
            str(history_db),
            "--history-limit",
            "20",
            "--html-out",
            str(dash_html),
            "--data-json-out",
            str(dash_data),
        ]
    )
    assert rc_run1_dash == 0

    # Simulate CI Run 2: carried-forward history DB + upstream UI job failure (missing ui.xml)
    # Guardrail 1: engine exits 1 (NO_GO) AND dashboard still renders with 2-run trend history!
    missing_ui_xml = junit_dir / "missing_ui.xml"
    rc_run2_engine = engine_main(
        [
            "--junit-xml",
            str(unit_xml),
            "--junit-xml",
            str(api_xml),
            "--junit-xml",
            str(sql_xml),
            "--junit-xml",
            str(missing_ui_xml),
            "--fault-summary",
            str(fault_json),
            "--history-db",
            str(history_db),
            "--run-id",
            "gha-1002-1",
            "--timestamp-utc",
            "2026-12-20T14:15:00Z",
            "--require-fault-matrix",
            "--json-out",
            str(report_json),
            "--md-out",
            str(report_md),
        ]
    )
    assert rc_run2_engine == 1

    rc_run2_dash = dashboard_main(
        [
            "--report-json",
            str(report_json),
            "--history-db",
            str(history_db),
            "--history-limit",
            "20",
            "--html-out",
            str(dash_html),
            "--data-json-out",
            str(dash_data),
        ]
    )
    assert rc_run2_dash == 0

    bundle = json.loads(dash_data.read_text(encoding="utf-8"))
    assert bundle["report"]["verdict"] == "NO_GO"
    assert bundle["trend_summary"]["runs_count"] == 2
    assert [r["run_id"] for r in bundle["trend_summary"]["runs"]] == ["gha-1001-1", "gha-1002-1"]

    for artifact in (report_json, report_md, dash_html, dash_data):
        txt = artifact.read_text(encoding="utf-8")
        assert "private_metadata" not in txt
        assert "answer_key_loaded" not in txt

    assert compute_app_tree_digest() == digest_before
