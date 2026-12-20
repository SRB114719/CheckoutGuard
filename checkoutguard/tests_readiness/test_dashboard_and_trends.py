"""Tests for M8 static HTML QA dashboard, history trends, SVG escaping, and opaque hygiene."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from readiness.engine import evaluate_release_readiness
from readiness.engine import main as engine_main
from reporting.dashboard import (
    DashboardGenerationError,
    load_report_from_json_text,
    render_dashboard_html,
)
from reporting.dashboard import main as dashboard_main
from reporting.trends import build_dashboard_payload, build_svg_chart, build_trend_summary
from tools.fault_matrix import compute_app_tree_digest


def _write_junit_run(
    path: Path,
    *,
    blocker_fail: bool = False,
    minor_skip: bool = False,
    demo_fail: bool = False,
    fail_msg: str = "AssertionError: check failed",
) -> Path:
    blocker_body = f'<failure message="{fail_msg}">trace</failure>' if blocker_fail else ""
    minor_body = '<skipped message="temporarily skipped"/>' if minor_skip else ""
    demo_body = '<failure message="demo flip">demo</failure>' if demo_fail else ""
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
    <testsuite name="pytest" tests="5" errors="0">
      <testcase classname="tests.unit.test_pricing" name="test_paise" time="0.01">
        <properties>
          <property name="suite" value="unit"/>
          <property name="severity" value="blocker"/>
          <property name="area" value="pricing"/>
          <property name="flow" value="checkout"/>
        </properties>
        {blocker_body}
      </testcase>
      <testcase classname="tests.api.test_catalogue" name="test_sort" time="0.02">
        <properties>
          <property name="suite" value="api"/>
          <property name="severity" value="minor"/>
          <property name="area" value="catalogue"/>
          <property name="flow" value="browse"/>
        </properties>
        {minor_body}
      </testcase>
      <testcase classname="tests.sql.test_inv" name="test_ledger" time="0.02">
        <properties>
          <property name="suite" value="sql"/>
          <property name="severity" value="critical"/>
          <property name="area" value="inventory"/>
          <property name="flow" value="admin"/>
        </properties>
      </testcase>
      <testcase classname="tests.ui.test_e2e" name="test_checkout" time="0.25">
        <properties>
          <property name="suite" value="ui"/>
          <property name="severity" value="blocker"/>
          <property name="area" value="storefront"/>
          <property name="flow" value="checkout"/>
        </properties>
      </testcase>
      <testcase classname="tests.ui.test_demo" name="test_flaky_demo_case" time="0.05">
        <properties>
          <property name="suite" value="ui"/>
          <property name="severity" value="minor"/>
          <property name="area" value="storefront"/>
          <property name="flow" value="browse"/>
          <property name="flaky_demo" value="true"/>
        </properties>
        {demo_body}
      </testcase>
    </testsuite>
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(xml, encoding="utf-8")
    return path


def _write_fault_json(path: Path, *, ft02_escaped: bool = False) -> Path:
    ft02_cls = "escaped" if ft02_escaped else "caught"
    caught_cnt = 1 if ft02_escaped else 2
    escaped_cnt = 1 if ft02_escaped else 0
    rate = 0.5 if ft02_escaped else 1.0
    payload = {
        "generated_at_utc": "2026-12-20T12:00:00+00:00",
        "total_faults": 2,
        "caught_count": caught_cnt,
        "escaped_count": escaped_cnt,
        "unrelated_failure_count": 0,
        "unverified_baseline_count": 0,
        "detection_rate": rate,
        "app_tree_unmodified": True,
        "results": [
            {
                "fault_id": "FT-01",
                "classification": "caught",
                "baseline_verified": True,
                "caught_by": ["tests/unit/test_pricing.py::test_paise"],
            },
            {
                "fault_id": "FT-02",
                "classification": ft02_cls,
                "baseline_verified": True,
                "caught_by": [] if ft02_escaped else ["tests/sql/test_inv.py::test_ledger"],
            },
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def test_m7_json_backwards_compatibility_and_zero_run_trend_edge_cases(tmp_path: Path) -> None:
    # Guardrail 1: M7 JSON report without failing_tests key must still validate cleanly
    xml = _write_junit_run(tmp_path / "clean.xml")
    report = evaluate_release_readiness(
        junit_xml_paths=[xml],
        run_id="m7-compat",
        timestamp_utc="2026-12-20T12:00:00Z",
    )
    legacy_dict = report.model_dump(mode="json")
    legacy_dict.pop("failing_tests")
    reloaded = load_report_from_json_text(json.dumps(legacy_dict))
    assert reloaded.failing_tests == ()

    # Guardrail 2a: Zero-run and single-run trend / SVG chart geometry edge cases
    empty_chart = build_svg_chart((), go_threshold=90.0, warn_threshold=75.0)
    assert empty_chart.points == ()
    assert empty_chart.polyline_points == ""

    empty_trend = build_trend_summary(history_rows=())
    assert empty_trend.runs_count == 0
    assert empty_trend.average_score == 0.0
    assert empty_trend.rolling_genuine_pass_rate_pct == 0.0
    assert empty_trend.latest_fault_detection_pct is None

    zero_limit_payload = build_dashboard_payload(reloaded, history_store=None, history_limit=0)
    zero_html = render_dashboard_html(zero_limit_payload)
    assert 'data-testid="empty-score-trend"' in zero_html
    assert 'data-testid="empty-detection-trend"' in zero_html

    single_payload = build_dashboard_payload(reloaded, history_store=None, history_limit=20)
    assert single_payload.trend_summary.runs_count == 1
    assert len(single_payload.trend_summary.score_chart.points) == 1
    # Single-run mode without fault matrix shows empty detection chart gracefully
    assert single_payload.trend_summary.detection_chart.points == ()


def test_multi_run_history_trends_heatmap_flaky_demo_isolation_and_cli(tmp_path: Path) -> None:
    digest_before = compute_app_tree_digest()
    history_db = tmp_path / "history" / "readiness.sqlite"

    # Run 101: NO_GO (FT-02 escaped + demo test failing so failing_tests section renders)
    xml_101 = _write_junit_run(tmp_path / "r101.xml", demo_fail=True)
    fault_101 = _write_fault_json(tmp_path / "f101.json", ft02_escaped=True)
    md_101 = tmp_path / "out" / "r101.md"
    rep_101 = evaluate_release_readiness(
        junit_xml_paths=[xml_101],
        fault_summary_path=fault_101,
        history_db_path=history_db,
        run_id="run-101",
        timestamp_utc="2026-12-20T10:00:00Z",
        md_out_path=md_101,
    )
    assert rep_101.verdict == "NO_GO"
    assert len(rep_101.failing_tests) == 1
    assert "## 2b. Failing & Errored Tests" in md_101.read_text(encoding="utf-8")

    # Run 102: GO_WITH_RISKS (1 skipped test within warn budget, all faults caught)
    xml_102 = _write_junit_run(tmp_path / "r102.xml", minor_skip=True, demo_fail=False)
    fault_102 = _write_fault_json(tmp_path / "f102.json", ft02_escaped=False)
    rep_102 = evaluate_release_readiness(
        junit_xml_paths=[xml_102],
        fault_summary_path=fault_102,
        history_db_path=history_db,
        run_id="run-102",
        timestamp_utc="2026-12-20T11:00:00Z",
    )
    assert rep_102.verdict == "GO_WITH_RISKS"

    # Run 103: GO (all tests pass, all faults caught, flaky_demo isolated from genuine flakiness)
    xml_103 = _write_junit_run(tmp_path / "r103.xml", demo_fail=False)
    json_103 = tmp_path / "out" / "r103.json"
    engine_html = tmp_path / "out" / "engine_dashboard.html"
    rc_engine = engine_main(
        [
            "--junit-xml",
            str(xml_103),
            "--fault-summary",
            str(fault_102),
            "--history-db",
            str(history_db),
            "--run-id",
            "run-103",
            "--timestamp-utc",
            "2026-12-20T12:00:00Z",
            "--json-out",
            str(json_103),
            "--html-out",
            str(engine_html),
        ]
    )
    assert rc_engine == 0
    assert engine_html.is_file()

    # Build dashboard + companion JSON directly from --history-db alone via reporting.dashboard CLI
    dash_html = tmp_path / "dashboard" / "index.html"
    dash_json = tmp_path / "dashboard" / "dashboard_data.json"
    rc_dash = dashboard_main(
        [
            "--history-db",
            str(history_db),
            "--history-limit",
            "10",
            "--html-out",
            str(dash_html),
            "--data-json-out",
            str(dash_json),
        ]
    )
    assert rc_dash == 0
    assert dash_html.is_file()
    assert dash_json.is_file()

    bundle = json.loads(dash_json.read_text(encoding="utf-8"))
    ts = bundle["trend_summary"]
    assert ts["runs_count"] == 3
    assert [r["run_id"] for r in ts["runs"]] == ["run-101", "run-102", "run-103"]
    assert ts["no_go_runs"] == 1
    assert ts["warn_runs"] == 1
    assert ts["go_runs"] == 1
    # Run 101 had flaky_demo failing, yet 4/4 genuine tests passed -> 100.0% genuine pass rate
    assert ts["runs"][0]["genuine_pass_rate_pct"] == 100.0
    assert ts["rolling_genuine_pass_rate_pct"] == 100.0

    heatmap = {row["fault_id"]: row["cells"] for row in ts["fault_heatmap_rows"]}
    assert sorted(heatmap) == ["FT-01", "FT-02"]
    assert [c["classification"] for c in heatmap["FT-02"]] == ["escaped", "caught", "caught"]

    html_text = dash_html.read_text(encoding="utf-8")
    for testid in (
        "verdict-banner",
        "policy-gates-table",
        "score-trend-chart",
        "detection-trend-chart",
        "suite-breakdown-table",
        "area-risk-table",
        "fault-matrix-table",
        "fault-heatmap-table",
        "flaky-summary-section",
        "run-history-table",
    ):
        assert f'data-testid="{testid}"' in html_text

    assert compute_app_tree_digest() == digest_before


def test_svg_and_html_xss_escaping_and_private_metadata_rejection(tmp_path: Path) -> None:
    # Guardrail 2b: XSS payloads inside run_id (SVG <title> & <text>) and failure_message
    malicious_run_id = '<script>alert("run")</script>'
    malicious_msg = "&quot;&gt;&lt;svg/onload=alert(9)&gt;"
    xml = _write_junit_run(
        tmp_path / "xss.xml",
        blocker_fail=True,
        fail_msg=malicious_msg,
    )
    fault_ok = _write_fault_json(tmp_path / "fault.json")
    html_out = tmp_path / "xss_out" / "index.html"
    report_json = tmp_path / "xss_out" / "report.json"

    evaluate_release_readiness(
        junit_xml_paths=[xml],
        fault_summary_path=fault_ok,
        run_id=malicious_run_id,
        timestamp_utc="2026-12-20T13:00:00Z",
        json_out_path=report_json,
        html_out_path=html_out,
    )
    rendered_html = html_out.read_text(encoding="utf-8")
    assert '<script>alert("run")</script>' not in rendered_html
    assert "<svg/onload=alert(9)>" not in rendered_html
    assert "&lt;script&gt;alert(&#34;run&#34;)&lt;/script&gt;" in rendered_html
    assert "&lt;svg/onload=alert(9)&gt;" in rendered_html

    # Schema & .private/ hygiene: injecting private fields or descriptive fault IDs is rejected
    tampered = json.loads(report_json.read_text(encoding="utf-8"))
    tampered["private_answer_key"] = {"FT-01": "SECRET_LEAK"}
    tampered_path = tmp_path / "tampered_private.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")

    with pytest.raises(DashboardGenerationError):
        load_report_from_json_text(tampered_path.read_text(encoding="utf-8"))

    assert (
        dashboard_main(
            [
                "--report-json",
                str(tampered_path),
                "--html-out",
                str(tmp_path / "rejected.html"),
            ]
        )
        == 1
    )

    # CLI validation error paths (no inputs, negative history-limit, missing history DB)
    assert dashboard_main(["--html-out", str(tmp_path / "no_input.html")]) == 1
    assert (
        dashboard_main(
            [
                "--report-json",
                str(report_json),
                "--history-limit",
                "-1",
                "--html-out",
                str(tmp_path / "neg.html"),
            ]
        )
        == 1
    )
    assert (
        dashboard_main(
            [
                "--history-db",
                str(tmp_path / "nonexistent.sqlite"),
                "--html-out",
                str(tmp_path / "missing_db.html"),
            ]
        )
        == 1
    )


def test_reporting_dashboard_and_readiness_engine_fresh_subprocess_imports(
    tmp_path: Path,
) -> None:
    """Regression test: ``python -m reporting.dashboard`` in a fresh interpreter must not cycle."""
    project_root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{project_root}{os.pathsep}{existing_pp}" if existing_pp else str(project_root)
    )

    xml = _write_junit_run(tmp_path / "subproc.xml")
    fault_json = _write_fault_json(tmp_path / "subproc_fault.json")
    report_json = tmp_path / "subproc_out" / "readiness_report.json"
    dash_html = tmp_path / "subproc_out" / "index.html"
    dash_data = tmp_path / "subproc_out" / "dashboard_data.json"

    engine_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "readiness.engine",
            "--junit-xml",
            str(xml),
            "--fault-summary",
            str(fault_json),
            "--run-id",
            "subproc-rc1",
            "--timestamp-utc",
            "2026-12-20T15:00:00Z",
            "--json-out",
            str(report_json),
        ],
        cwd=str(project_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert engine_proc.returncode == 0, engine_proc.stderr

    dash_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "reporting.dashboard",
            "--report-json",
            str(report_json),
            "--html-out",
            str(dash_html),
            "--data-json-out",
            str(dash_data),
        ],
        cwd=str(project_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert dash_proc.returncode == 0, dash_proc.stderr
    assert dash_html.is_file()
    assert dash_data.is_file()
