"""Verification tests for the zero-touch isolated temp-overlay fault-matrix runner."""

import os
import subprocess
import sys
from pathlib import Path

from tools.fault_catalog import FAULT_CATALOG, FAULTS_BY_ID, FaultSpec
from tools.fault_matrix import (
    PROJECT_ROOT,
    apply_fault_to_source,
    classify_fault_run,
    compute_app_tree_digest,
    materialize_overlay,
    parse_junit_xml,
    run_fault_matrix,
)
from tools.join_answer_key import join_summary_with_answer_key


def test_fault_catalog_snippets_match_app_uniquely_and_stay_opaque() -> None:
    assert len(FAULT_CATALOG) == 8
    assert [spec.fault_id for spec in FAULT_CATALOG] == [f"FT-0{i}" for i in range(1, 9)]

    for spec in FAULT_CATALOG:
        source_path = PROJECT_ROOT / spec.rel_path
        assert source_path.is_file(), f"Missing target file for {spec.fault_id}: {spec.rel_path}"
        original = source_path.read_text(encoding="utf-8")
        mutated = apply_fault_to_source(original, spec)
        assert mutated != original
        assert spec.linked_tests
        assert spec.expected_failure_substrings
        linked_files = {ln.split("::")[0] for ln in spec.linked_tests}
        assert linked_files.issubset(set(spec.default_test_targets))


def test_temp_overlay_takes_precedence_over_editable_finder_and_cwd(tmp_path: Path) -> None:
    overlay_dir = tmp_path / "overlay"
    spec = FAULTS_BY_ID["FT-01"]
    materialize_overlay(overlay_dir, spec, project_root=PROJECT_ROOT)

    # Stamp a sentinel attribute inside the overlay copy of app/__init__.py
    overlay_init = overlay_dir / "app" / "__init__.py"
    overlay_init.write_text('OVERLAY_SENTINEL = "FROM_TEMP_OVERLAY"\n', encoding="utf-8")

    # Probe inside a child Python process run from PROJECT_ROOT (just like pytest runs)
    # where both cwd (PROJECT_ROOT) and setuptools' _EditableFinder are active.
    probe_test = tmp_path / "test_overlay_probe.py"
    probe_test.write_text(
        "from pathlib import Path\n"
        "import app\n"
        "import app.services.pricing_service as ps\n"
        "\n"
        "def test_imports_come_from_overlay():\n"
        '    assert getattr(app, "OVERLAY_SENTINEL", None) == "FROM_TEMP_OVERLAY"\n'
        f"    expected_root = Path({str((overlay_dir / 'app').resolve())!r})\n"
        "    assert Path(app.__file__).resolve().is_relative_to(expected_root)\n"
        "    assert Path(ps.__file__).resolve().is_relative_to(expected_root)\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(overlay_dir.resolve()), str(PROJECT_ROOT.resolve())])
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-o", "addopts=", str(probe_test)],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Overlay precedence probe failed:\n{proc.stdout}\n{proc.stderr}"


def _write_xml(path: Path, body: str) -> Path:
    path.write_text(f'<?xml version="1.0" encoding="utf-8"?>\n{body}\n', encoding="utf-8")
    return path


def test_classify_fault_run_strictly_requires_actual_failure_never_skipped_or_error(
    tmp_path: Path,
) -> None:
    spec = FaultSpec(
        fault_id="FT-99",
        rel_path="app/services/pricing_service.py",
        target_snippet="a",
        mutated_snippet="b",
        linked_tests=("tests/unit/test_pricing.py::test_target",),
        expected_failure_substrings=("EXPECTED_TOKEN",),
        default_test_targets=("tests/unit/test_pricing.py",),
    )

    clean_base = parse_junit_xml(
        _write_xml(
            tmp_path / "base_ok.xml",
            '<testsuite name="pytest" errors="0" failures="0" skipped="0" tests="2">'
            '<testcase classname="tests.unit.test_pricing" name="test_target" />'
            '<testcase classname="tests.unit.test_pricing" name="test_other" />'
            "</testsuite>",
        )
    )

    # 1) Skipped baseline linked test -> unverified_baseline (disabled fault is not proof of fix)
    skipped_base = parse_junit_xml(
        _write_xml(
            tmp_path / "base_skip.xml",
            '<testsuite name="pytest" errors="0" failures="0" skipped="1" tests="1">'
            '<testcase classname="tests.unit.test_pricing" name="test_target">'
            '<skipped message="skipped" />'
            "</testcase></testsuite>",
        )
    )
    expected_fail_report = parse_junit_xml(
        _write_xml(
            tmp_path / "fault_caught.xml",
            '<testsuite name="pytest" errors="0" failures="1" skipped="0" tests="2">'
            '<testcase classname="tests.unit.test_pricing" name="test_target">'
            '<failure message="AssertionError: EXPECTED_TOKEN">trace</failure>'
            "</testcase>"
            '<testcase classname="tests.unit.test_pricing" name="test_other" />'
            "</testsuite>",
        )
    )
    res_unverified = classify_fault_run(
        spec, baseline_report=skipped_base, fault_report=expected_fail_report
    )
    assert res_unverified.classification == "unverified_baseline"

    # 2) Clean baseline + expected linked failure with expected token -> caught
    res_caught = classify_fault_run(
        spec, baseline_report=clean_base, fault_report=expected_fail_report
    )
    assert res_caught.classification == "caught"
    assert res_caught.caught_by == ("tests/unit/test_pricing.py::test_target",)

    # 3) Skipped outcome on fault run NEVER counts as caught
    fault_skipped = parse_junit_xml(
        _write_xml(
            tmp_path / "fault_skip.xml",
            '<testsuite name="pytest" errors="0" failures="0" skipped="1" tests="1">'
            '<testcase classname="tests.unit.test_pricing" name="test_target">'
            '<skipped message="EXPECTED_TOKEN" />'
            "</testcase></testsuite>",
        )
    )
    res_skip = classify_fault_run(spec, baseline_report=clean_base, fault_report=fault_skipped)
    assert res_skip.classification == "unrelated_failure"

    # 4) Error outcome (<error>) on fault run NEVER counts as caught even if message has token
    fault_error = parse_junit_xml(
        _write_xml(
            tmp_path / "fault_err.xml",
            '<testsuite name="pytest" errors="1" failures="0" skipped="0" tests="1">'
            '<testcase classname="tests.unit.test_pricing" name="test_target">'
            '<error message="RuntimeError: EXPECTED_TOKEN">boom</error>'
            "</testcase></testsuite>",
        )
    )
    res_err = classify_fault_run(spec, baseline_report=clean_base, fault_report=fault_error)
    assert res_err.classification == "unrelated_failure"

    # 5) Unrelated test failure (or wrong failure reason) -> unrelated_failure (never caught)
    wrong_test_failed = parse_junit_xml(
        _write_xml(
            tmp_path / "fault_wrong_test.xml",
            '<testsuite name="pytest" errors="0" failures="1" skipped="0" tests="2">'
            '<testcase classname="tests.unit.test_pricing" name="test_target" />'
            '<testcase classname="tests.unit.test_pricing" name="test_other">'
            '<failure message="AssertionError: EXPECTED_TOKEN">trace</failure>'
            "</testcase></testsuite>",
        )
    )
    assert (
        classify_fault_run(
            spec, baseline_report=clean_base, fault_report=wrong_test_failed
        ).classification
        == "unrelated_failure"
    )

    # 6) All tests pass with fault injected -> escaped
    assert (
        classify_fault_run(spec, baseline_report=clean_base, fault_report=clean_base).classification
        == "escaped"
    )


def test_run_fault_matrix_end_to_end_preserves_app_tree_and_joins_answer_key(
    tmp_path: Path,
) -> None:
    digest_before = compute_app_tree_digest()
    reports_dir = tmp_path / "matrix_reports"

    summary = run_fault_matrix(
        fault_ids=("FT-01", "FT-06", "FT-08"),
        full_suite=False,
        reports_dir=reports_dir,
    )
    digest_after = compute_app_tree_digest()

    assert digest_before == digest_after
    assert summary.app_tree_unmodified is True
    assert summary.total_faults == 3
    assert summary.caught_count == 3
    assert summary.escaped_count == 0
    assert summary.unrelated_failure_count == 0
    assert summary.detection_rate == 1.0

    # Verify JUnit XML artifacts preserved <properties> for M7 readiness ingestion
    ft01_report = parse_junit_xml(reports_dir / "FT-01" / "junit.xml")
    assert any(case.properties.get("area") == "pricing" for case in ft01_report.cases)

    summary_json = (reports_dir / "fault_matrix_summary.json").read_text(encoding="utf-8")
    import json

    raw_summary = json.loads(summary_json)

    # CI-safe fallback when answer key file does not exist
    no_key = join_summary_with_answer_key(
        raw_summary, answer_key_path=tmp_path / "missing_key.json"
    )
    assert no_key["answer_key_loaded"] is False
    assert "private_metadata" not in no_key["results"][0]

    # Local join when answer key exists
    mock_key = tmp_path / "answer_key.json"
    mock_key.write_text(
        json.dumps({"faults": {"FT-01": {"title": "Local private title"}}}),
        encoding="utf-8",
    )
    with_key = join_summary_with_answer_key(raw_summary, answer_key_path=mock_key)
    assert with_key["answer_key_loaded"] is True
    assert with_key["results"][0]["private_metadata"]["title"] == "Local private title"
