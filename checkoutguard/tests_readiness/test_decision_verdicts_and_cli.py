"""End-to-end tests for GO / GO_WITH_RISKS / NO_GO verdicts, CLI exit codes, and opaque reports."""

import json
from pathlib import Path

from readiness.engine import main as engine_main
from tools.fault_matrix import compute_app_tree_digest


def _write_all_suites_junit(
    path: Path,
    *,
    blocker_fail: bool = False,
    minor_fail: bool = False,
    include_ui: bool = True,
) -> Path:
    ui_case = (
        """
      <testcase classname="tests.ui.test_checkout_e2e" name="test_happy_checkout" time="0.45">
        <properties>
          <property name="suite" value="ui"/>
          <property name="severity" value="blocker"/>
          <property name="area" value="storefront"/>
          <property name="flow" value="checkout"/>
        </properties>
      </testcase>
        """
        if include_ui
        else ""
    )
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
    <testsuite name="pytest" tests="{4 if include_ui else 3}" errors="0">
      <testcase classname="tests.unit.test_pricing" name="test_tax_paise" time="0.01">
        <properties>
          <property name="suite" value="unit"/>
          <property name="severity" value="blocker"/>
          <property name="area" value="pricing"/>
          <property name="flow" value="checkout"/>
        </properties>
        {"<failure message='AssertionError: tax mismatch'>trace</failure>" if blocker_fail else ""}
      </testcase>
      <testcase classname="tests.api.test_catalogue" name="test_search_hint" time="0.02">
        <properties>
          <property name="suite" value="api"/>
          <property name="severity" value="minor"/>
          <property name="area" value="catalogue"/>
          <property name="flow" value="browse"/>
        </properties>
        {"<failure message='AssertionError: minor sort'>trace</failure>" if minor_fail else ""}
      </testcase>
      <testcase classname="tests.sql.test_ledger" name="test_stock_parity" time="0.03">
        <properties>
          <property name="suite" value="sql"/>
          <property name="severity" value="critical"/>
          <property name="area" value="inventory"/>
          <property name="flow" value="admin"/>
        </properties>
      </testcase>
      {ui_case}
    </testsuite>
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(xml, encoding="utf-8")
    return path


def _write_fault_summary(
    path: Path,
    *,
    escaped: bool = False,
    app_unmodified: bool = True,
    inject_private_leak: bool = False,
) -> Path:
    entry = {
        "fault_id": "FT-01",
        "classification": "escaped" if escaped else "caught",
        "baseline_verified": True,
        "caught_by": [] if escaped else ["tests/unit/test_pricing.py::test_tax_paise"],
        "failed_tests": [] if escaped else ["tests/unit/test_pricing.py::test_tax_paise"],
        "errored_tests": [],
        "skipped_linked_tests": [],
    }
    if inject_private_leak:
        entry["private_metadata"] = {
            "title": "TOP_SECRET_PRIVATE_ANSWER_KEY_TITLE",
            "root_cause": "TOP_SECRET_PRIVATE_ROOT_CAUSE",
        }
    payload = {
        "generated_at_utc": "2026-12-20T08:00:00+00:00",
        "total_faults": 1,
        "caught_count": 0 if escaped else 1,
        "escaped_count": 1 if escaped else 0,
        "unrelated_failure_count": 0,
        "unverified_baseline_count": 0,
        "detection_rate": 0.0 if escaped else 1.0,
        "app_tree_unmodified": app_unmodified,
        "results": [entry],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def test_cli_go_verdict_deterministic_outputs_and_zero_private_leakage(tmp_path: Path) -> None:
    digest_before = compute_app_tree_digest()

    junit_xml = _write_all_suites_junit(tmp_path / "inputs" / "junit_all.xml")
    fault_json = _write_fault_summary(
        tmp_path / "inputs" / "fault_summary.json",
        inject_private_leak=True,
    )
    json_out = tmp_path / "deep" / "out" / "readiness_report.json"
    md_out = tmp_path / "deep" / "out" / "readiness_report.md"
    history_db = tmp_path / "deep" / "history" / "runs.sqlite"

    rc = engine_main(
        [
            "--junit-xml",
            str(junit_xml),
            "--fault-summary",
            str(fault_json),
            "--history-db",
            str(history_db),
            "--run-id",
            "release-rc1",
            "--timestamp-utc",
            "2026-12-20T09:00:00Z",
            "--require-fault-matrix",
            "--json-out",
            str(json_out),
            "--md-out",
            str(md_out),
        ]
    )
    assert rc == 0
    assert json_out.is_file()
    assert md_out.is_file()

    json_text = json_out.read_text(encoding="utf-8")
    md_text = md_out.read_text(encoding="utf-8")
    parsed = json.loads(json_text)

    assert parsed["verdict"] == "GO"
    assert parsed["readiness_score"] == 100.0
    assert parsed["generated_at_utc"] == "2026-12-20T09:00:00+00:00"
    assert "`GO`" in md_text
    assert "`FT-01`" in md_text

    # Guardrail 2: strictly zero .private/ answer-key strings in JSON or Markdown outputs
    for secret in ("TOP_SECRET_PRIVATE_ANSWER_KEY_TITLE", "TOP_SECRET_PRIVATE_ROOT_CAUSE"):
        assert secret not in json_text
        assert secret not in md_text

    assert compute_app_tree_digest() == digest_before


def test_cli_go_with_risks_warn_verdict_and_strict_warn_exit_code(tmp_path: Path) -> None:
    junit_xml = _write_all_suites_junit(
        tmp_path / "warn_junit.xml",
        minor_fail=True,
    )
    fault_json = _write_fault_summary(tmp_path / "fault_ok.json")
    json_out = tmp_path / "warn_out" / "report.json"

    rc_normal = engine_main(
        [
            "--junit-xml",
            str(junit_xml),
            "--fault-summary",
            str(fault_json),
            "--run-id",
            "warn-run",
            "--timestamp-utc",
            "2026-12-20T09:10:00Z",
            "--json-out",
            str(json_out),
        ]
    )
    assert rc_normal == 0
    data = json.loads(json_out.read_text(encoding="utf-8"))
    assert data["verdict"] == "GO_WITH_RISKS"
    assert data["readiness_score"] == 97.0

    rc_strict = engine_main(
        [
            "--junit-xml",
            str(junit_xml),
            "--fault-summary",
            str(fault_json),
            "--run-id",
            "warn-run-strict",
            "--timestamp-utc",
            "2026-12-20T09:11:00Z",
            "--strict-warn",
        ]
    )
    assert rc_strict == 2


def test_cli_no_go_verdicts_across_blocker_missing_suite_escaped_fault_and_malformed_xml(
    tmp_path: Path,
) -> None:
    ok_fault = _write_fault_summary(tmp_path / "ok_fault.json")

    # 1. Blocker failure -> NO_GO (exit 1)
    blocker_xml = _write_all_suites_junit(tmp_path / "blocker.xml", blocker_fail=True)
    assert (
        engine_main(
            [
                "--junit-xml",
                str(blocker_xml),
                "--fault-summary",
                str(ok_fault),
                "--timestamp-utc",
                "2026-12-20T09:20:00Z",
            ]
        )
        == 1
    )

    # 2. Missing required UI suite -> NO_GO (exit 1) unless --allow-partial-suites
    no_ui_xml = _write_all_suites_junit(tmp_path / "no_ui.xml", include_ui=False)
    assert (
        engine_main(
            [
                "--junit-xml",
                str(no_ui_xml),
                "--fault-summary",
                str(ok_fault),
                "--timestamp-utc",
                "2026-12-20T09:21:00Z",
            ]
        )
        == 1
    )
    assert (
        engine_main(
            [
                "--junit-xml",
                str(no_ui_xml),
                "--fault-summary",
                str(ok_fault),
                "--allow-partial-suites",
                "--timestamp-utc",
                "2026-12-20T09:21:00Z",
            ]
        )
        == 0
    )

    # 3. Escaped fault -> NO_GO (exit 1)
    clean_xml = _write_all_suites_junit(tmp_path / "clean.xml")
    escaped_fault = _write_fault_summary(tmp_path / "escaped_fault.json", escaped=True)
    assert (
        engine_main(
            [
                "--junit-xml",
                str(clean_xml),
                "--fault-summary",
                str(escaped_fault),
                "--timestamp-utc",
                "2026-12-20T09:22:00Z",
            ]
        )
        == 1
    )

    # 4. Missing / malformed XML -> NO_GO (exit 1) while still emitting diagnostic JSON/MD
    broken_xml = tmp_path / "broken.xml"
    broken_xml.write_text("<testsuite><testcase>", encoding="utf-8")
    diag_json = tmp_path / "diag" / "no_go.json"
    diag_md = tmp_path / "diag" / "no_go.md"
    rc_broken = engine_main(
        [
            "--junit-xml",
            str(broken_xml),
            "--timestamp-utc",
            "2026-12-20T09:25:00Z",
            "--json-out",
            str(diag_json),
            "--md-out",
            str(diag_md),
        ]
    )
    assert rc_broken == 1
    diag_payload = json.loads(diag_json.read_text(encoding="utf-8"))
    assert diag_payload["verdict"] == "NO_GO"
    assert diag_payload["readiness_score"] == 0.0
    assert diag_payload["diagnostics"]["xml_errors"]
    assert "`NO_GO`" in diag_md.read_text(encoding="utf-8")
