"""Tests for JUnit XML ``<properties>`` ingestion, TOML policy, and opaque fault stripping."""

import json
from pathlib import Path

import pytest

from readiness.ingest import ingest_fault_matrix_summary, ingest_junit_xml_files
from readiness.policy import PolicyConfigError, load_policy


def _write_junit_suite(
    path: Path,
    *,
    suite: str,
    severity: str = "blocker",
    area: str = "orders",
    flow: str = "checkout",
    test_name: str = "test_case",
    outcome: str = "passed",
    flaky_demo: bool = False,
    include_properties: bool = True,
    suite_errors: int = 0,
) -> Path:
    demo_prop = '<property name="flaky_demo" value="true"/>' if flaky_demo else ""
    props_xml = (
        f"""
        <properties>
          <property name="suite" value="{suite}"/>
          <property name="severity" value="{severity}"/>
          <property name="area" value="{area}"/>
          <property name="flow" value="{flow}"/>
          {demo_prop}
        </properties>
        """
        if include_properties
        else ""
    )
    body_xml = ""
    if outcome == "failed":
        body_xml = '<failure message="AssertionError: expected 200">trace line</failure>'
    elif outcome == "error":
        body_xml = '<error message="RuntimeError: fixture crash">setup trace</error>'
    elif outcome == "skipped":
        body_xml = '<skipped message="temporarily skipped"/>'

    xml = f"""<?xml version="1.0" encoding="utf-8"?>
    <testsuites>
      <testsuite name="pytest" tests="1" errors="{suite_errors}">
        <testcase classname="tests.{suite}.test_sample" name="{test_name}" time="0.125">
          {props_xml}
          {body_xml}
        </testcase>
      </testsuite>
    </testsuites>
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(xml, encoding="utf-8")
    return path


def test_load_default_and_invalid_policy_configs(tmp_path: Path) -> None:
    policy = load_policy()
    assert policy.schema_version == 1
    assert policy.taxonomy.required_suites == ("unit", "api", "sql", "ui")
    assert policy.thresholds.go_min_score == 90.0
    assert policy.thresholds.warn_min_score == 75.0

    with pytest.raises(PolicyConfigError, match="does not exist"):
        load_policy(tmp_path / "missing_policy.toml")

    empty_file = tmp_path / "empty.toml"
    empty_file.write_text("   \n", encoding="utf-8")
    with pytest.raises(PolicyConfigError, match="empty"):
        load_policy(empty_file)

    bad_toml = tmp_path / "bad_syntax.toml"
    bad_toml.write_text("schema_version = [unclosed", encoding="utf-8")
    with pytest.raises(PolicyConfigError, match="Invalid TOML syntax"):
        load_policy(bad_toml)

    inverted = tmp_path / "inverted.toml"
    raw = (Path(__file__).resolve().parents[1] / "readiness" / "config" / "policy.toml").read_text(
        encoding="utf-8"
    )
    inverted.write_text(
        raw.replace("go_min_score = 90.0", "go_min_score = 70.0"),
        encoding="utf-8",
    )
    with pytest.raises(PolicyConfigError, match="warn_min_score must be <= go_min_score"):
        load_policy(inverted)


def test_ingest_multi_suite_junit_xml_and_malformed_edge_cases(tmp_path: Path) -> None:
    policy = load_policy()

    xml_paths = [
        _write_junit_suite(
            tmp_path / "unit.xml", suite="unit", severity="critical", area="pricing"
        ),
        _write_junit_suite(tmp_path / "api.xml", suite="api", severity="blocker", area="security"),
        _write_junit_suite(tmp_path / "sql.xml", suite="sql", severity="blocker", area="inventory"),
        _write_junit_suite(
            tmp_path / "ui.xml",
            suite="ui",
            severity="major",
            area="storefront",
            flaky_demo=True,
        ),
    ]
    bundle = ingest_junit_xml_files(xml_paths, policy=policy)
    assert len(bundle.cases) == 4
    assert bundle.diagnostics.xml_errors == ()
    assert bundle.diagnostics.metadata_violations == ()
    assert bundle.diagnostics.duplicate_nodeids == ()
    assert {c.suite for c in bundle.cases} == {"unit", "api", "sql", "ui"}
    assert sum(1 for c in bundle.cases if c.flaky_demo) == 1

    # Edge cases: empty path list, missing file, empty file, malformed XML, wrong root, zero cases
    empty_bundle = ingest_junit_xml_files([], policy=policy)
    assert "No JUnit XML input paths" in empty_bundle.diagnostics.xml_errors[0]

    blank_xml = tmp_path / "blank.xml"
    blank_xml.write_text("", encoding="utf-8")
    malformed_xml = tmp_path / "malformed.xml"
    malformed_xml.write_text("<testsuite><testcase></testsuite>", encoding="utf-8")
    wrong_root_xml = tmp_path / "wrong_root.xml"
    wrong_root_xml.write_text("<report/>", encoding="utf-8")
    zero_cases_xml = tmp_path / "zero.xml"
    zero_cases_xml.write_text('<testsuite name="pytest" tests="0"/>', encoding="utf-8")

    edge_bundle = ingest_junit_xml_files(
        [
            tmp_path / "does_not_exist.xml",
            blank_xml,
            malformed_xml,
            wrong_root_xml,
            zero_cases_xml,
        ],
        policy=policy,
    )
    assert len(edge_bundle.diagnostics.xml_errors) == 5

    # Duplicate nodeid + missing metadata + runtime error detection
    no_props_xml = _write_junit_suite(
        tmp_path / "no_props.xml",
        suite="api",
        test_name="test_case",
        outcome="error",
        include_properties=False,
        suite_errors=1,
    )
    dup_and_meta = ingest_junit_xml_files([xml_paths[1], no_props_xml], policy=policy)
    assert dup_and_meta.diagnostics.suite_error_count == 1
    assert dup_and_meta.diagnostics.duplicate_nodeids == ("tests/api/test_sample.py::test_case",)
    assert len(dup_and_meta.diagnostics.metadata_violations) == 1


def test_fault_matrix_ingestion_strips_private_answer_key_fields_and_rejects_non_opaque_ids(
    tmp_path: Path,
) -> None:
    annotated_payload = {
        "generated_at_utc": "2026-12-20T08:00:00+00:00",
        "answer_key_loaded": True,
        "note": "PRIVATE_NOTE_MUST_NOT_APPEAR",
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
                "caught_by": ["tests/unit/test_pricing.py::test_pricing"],
                "failed_tests": ["tests/unit/test_pricing.py::test_pricing"],
                "errored_tests": [],
                "skipped_linked_tests": [],
                "private_metadata": {
                    "title": "SECRET_TAX_FAULT_TITLE",
                    "root_cause": "SECRET_ROOT_CAUSE",
                    "business_impact": "SECRET_IMPACT",
                },
            },
            {
                "fault_id": "FT-02",
                "classification": "caught",
                "baseline_verified": True,
                "caught_by": ["tests/sql/test_coupon_service.py::test_coupon"],
            },
        ],
    }
    summary_file = tmp_path / "annotated_fault_summary.json"
    summary_file.write_text(json.dumps(annotated_payload), encoding="utf-8")

    evidence, errors = ingest_fault_matrix_summary(summary_file)
    assert errors == ()
    assert evidence is not None
    serialized = evidence.model_dump_json()
    assert "FT-01" in serialized and "FT-02" in serialized
    assert "SECRET_TAX_FAULT_TITLE" not in serialized
    assert "SECRET_ROOT_CAUSE" not in serialized
    assert "PRIVATE_NOTE_MUST_NOT_APPEAR" not in serialized
    assert "private_metadata" not in serialized

    # Non-opaque fault ID must fail schema validation
    non_opaque = dict(annotated_payload)
    non_opaque["results"] = [
        {
            "fault_id": "TAX_BUG_DESCRIPTIVE_ID",
            "classification": "caught",
            "baseline_verified": True,
        }
    ]
    bad_file = tmp_path / "bad_fault_id.json"
    bad_file.write_text(json.dumps(non_opaque), encoding="utf-8")
    bad_evidence, bad_errors = ingest_fault_matrix_summary(bad_file)
    assert bad_evidence is None
    assert len(bad_errors) == 1
    assert "opaque fault-ID format" in bad_errors[0]
