"""Tests for SQLite run-history idempotency, flaky-demo isolation, scoring, and comparison."""

import sqlite3
from pathlib import Path

import pytest

from readiness.engine import evaluate_release_readiness
from readiness.models import (
    FlakySummary,
    IngestedSuiteBundle,
    IngestedTestCase,
    IngestionDiagnostics,
)
from readiness.policy import load_policy
from readiness.scoring import compute_score_breakdown
from readiness.store import DuplicateRunIdError, ReadinessHistoryStore


def _write_four_suite_xml(
    xml_path: Path,
    *,
    cart_outcome: str = "passed",
    demo_outcome: str = "passed",
) -> Path:
    cart_fail_xml = (
        "<failure message='minor glitch'>assert False</failure>" if cart_outcome == "failed" else ""
    )
    demo_fail_xml = (
        "<failure message='demo oscillation'>demo</failure>" if demo_outcome == "failed" else ""
    )
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
    <testsuite name="pytest" tests="5" errors="0">
      <testcase classname="tests.unit.test_money" name="test_paise" time="0.01">
        <properties>
          <property name="suite" value="unit"/>
          <property name="severity" value="blocker"/>
          <property name="area" value="pricing"/>
          <property name="flow" value="checkout"/>
        </properties>
      </testcase>
      <testcase classname="tests.api.test_cart" name="test_cart_item" time="0.02">
        <properties>
          <property name="suite" value="api"/>
          <property name="severity" value="minor"/>
          <property name="area" value="cart"/>
          <property name="flow" value="cart"/>
        </properties>
        {cart_fail_xml}
      </testcase>
      <testcase classname="tests.sql.test_inv" name="test_ledger" time="0.02">
        <properties>
          <property name="suite" value="sql"/>
          <property name="severity" value="blocker"/>
          <property name="area" value="inventory"/>
          <property name="flow" value="checkout"/>
        </properties>
      </testcase>
      <testcase classname="tests.ui.test_shop" name="test_browse" time="0.20">
        <properties>
          <property name="suite" value="ui"/>
          <property name="severity" value="critical"/>
          <property name="area" value="storefront"/>
          <property name="flow" value="browse"/>
        </properties>
      </testcase>
      <testcase classname="tests.ui.test_demo" name="test_flaky_showcase" time="0.10">
        <properties>
          <property name="suite" value="ui"/>
          <property name="severity" value="major"/>
          <property name="area" value="storefront"/>
          <property name="flow" value="browse"/>
          <property name="flaky_demo" value="true"/>
        </properties>
        {demo_fail_xml}
      </testcase>
    </testsuite>
    """
    xml_path.parent.mkdir(parents=True, exist_ok=True)
    xml_path.write_text(xml, encoding="utf-8")
    return xml_path


def test_compute_score_breakdown_weights_and_buckets() -> None:
    policy = load_policy()
    cases = (
        IngestedTestCase(
            nodeid="tests/unit/test_a.py::test_1",
            outcome="passed",
            suite="unit",
            severity="blocker",
            area="pricing",
            flow="checkout",
        ),
        IngestedTestCase(
            nodeid="tests/api/test_b.py::test_2",
            outcome="failed",
            suite="api",
            severity="major",
            area="orders",
            flow="checkout",
        ),
        IngestedTestCase(
            nodeid="tests/sql/test_c.py::test_3",
            outcome="skipped",
            suite="sql",
            severity="minor",
            area="inventory",
            flow="admin",
        ),
    )
    bundle = IngestedSuiteBundle(cases=cases, diagnostics=IngestionDiagnostics())
    breakdown = compute_score_breakdown(
        bundle=bundle,
        policy=policy,
        flaky_summary=FlakySummary(),
        fault_matrix=None,
    )
    # 1 major failure (10.0) + 1 skipped test (2.0) = 12.0 penalty -> score 88.0
    assert breakdown.total_penalty == 12.0
    assert breakdown.readiness_score == 88.0
    assert breakdown.penalties_by_reason == {"major_failures": 10.0, "skipped_tests": 2.0}
    suite_map = {b.name: b for b in breakdown.by_suite}
    assert suite_map["api"].major_failures == 1
    assert suite_map["sql"].skipped == 1
    assert suite_map["ui"].total == 0


def test_history_store_parent_dirs_duplicate_run_id_policies_flaky_and_comparison(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "nested" / "artifacts" / "history" / "readiness.sqlite"
    assert not db_path.parent.exists()

    xml_run1 = _write_four_suite_xml(
        tmp_path / "run1.xml",
        cart_outcome="passed",
        demo_outcome="failed",
    )
    rep1 = evaluate_release_readiness(
        junit_xml_paths=[xml_run1],
        run_id="run-001",
        timestamp_utc="2026-12-20T08:00:00Z",
        history_db_path=db_path,
    )
    assert db_path.is_file()
    assert rep1.comparison is None

    # Re-writing duplicate --run-id with on_conflict="error" raises DuplicateRunIdError
    with pytest.raises(DuplicateRunIdError, match="run-001"):
        evaluate_release_readiness(
            junit_xml_paths=[xml_run1],
            run_id="run-001",
            timestamp_utc="2026-12-20T08:05:00Z",
            history_db_path=db_path,
            history_on_conflict="error",
        )

    # Re-writing duplicate --run-id with default on_conflict="replace" upserts cleanly
    xml_run1_clean = _write_four_suite_xml(
        tmp_path / "run1_clean.xml",
        cart_outcome="passed",
        demo_outcome="passed",
    )
    rep1_replaced = evaluate_release_readiness(
        junit_xml_paths=[xml_run1_clean],
        run_id="run-001",
        timestamp_utc="2026-12-20T08:01:00Z",
        history_db_path=db_path,
        history_on_conflict="replace",
    )
    assert rep1_replaced.failed_tests == 0

    with sqlite3.connect(str(db_path)) as conn:
        run_count = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        outcome_count = conn.execute(
            "SELECT COUNT(*) FROM test_outcomes WHERE run_id = 'run-001'"
        ).fetchone()[0]
    assert run_count == 1
    assert outcome_count == 5

    # Run 2: demo test fails (oscillates pass -> fail), cart fails (pass -> fail)
    xml_run2 = _write_four_suite_xml(
        tmp_path / "run2.xml",
        cart_outcome="failed",
        demo_outcome="passed",
    )
    # First record a run where demo_outcome="failed" so demo flips without affecting genuine flaky
    xml_run2_demo_flip = _write_four_suite_xml(
        tmp_path / "run2_demo.xml",
        cart_outcome="passed",
        demo_outcome="failed",
    )
    evaluate_release_readiness(
        junit_xml_paths=[xml_run2_demo_flip],
        run_id="run-002",
        timestamp_utc="2026-12-20T08:10:00Z",
        history_db_path=db_path,
    )

    # Run 3: demo passes again (pass -> fail -> pass), cart fails (pass -> pass -> fail)
    rep3 = evaluate_release_readiness(
        junit_xml_paths=[xml_run2],
        run_id="run-003",
        timestamp_utc="2026-12-20T08:20:00Z",
        history_db_path=db_path,
    )
    assert len(rep3.flaky_summary.demo_flaky_tests) == 1
    assert rep3.flaky_summary.demo_flaky_tests[0].flip_count == 2
    assert len(rep3.flaky_summary.genuine_flaky_tests) == 1
    assert (
        rep3.flaky_summary.genuine_flaky_tests[0].nodeid == "tests/api/test_cart.py::test_cart_item"
    )
    assert rep3.comparison is not None
    assert rep3.comparison.previous_run_id == "run-002"
    assert rep3.comparison.new_failures == ("tests/api/test_cart.py::test_cart_item",)
    assert rep3.comparison.fixed_tests == ("tests/ui/test_demo.py::test_flaky_showcase",)

    # Direct store invalid conflict mode check
    store = ReadinessHistoryStore(db_path)
    with pytest.raises(ValueError, match="Unsupported on_conflict"):
        store.record_run(
            report=rep3,
            cases=(),
            report_json="{}",
            on_conflict="ignore",  # type: ignore[arg-type]
        )
