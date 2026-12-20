"""Eight-gate release-readiness policy evaluator producing GO / GO_WITH_RISKS / NO_GO."""

from readiness.models import (
    FailedTestSummary,
    FaultMatrixEvidence,
    FlakySummary,
    IngestedSuiteBundle,
    PolicyGateResult,
    ReadinessReport,
    ReadinessVerdict,
    RunComparison,
    ScoreBreakdown,
)
from readiness.policy import ReadinessPolicy

_SEVERITY_SORT_RANK: dict[str | None, int] = {
    "blocker": 0,
    "critical": 1,
    "major": 2,
    "minor": 3,
    None: 4,
}


def evaluate_policy_gates(
    *,
    run_id: str,
    generated_at_utc: str,
    bundle: IngestedSuiteBundle,
    policy: ReadinessPolicy,
    score_breakdown: ScoreBreakdown,
    flaky_summary: FlakySummary,
    fault_matrix: FaultMatrixEvidence | None,
    comparison: RunComparison | None,
    require_all_suites: bool = True,
    require_fault_matrix: bool = False,
) -> ReadinessReport:
    """Evaluate all 8 policy gates in deterministic order and build ``ReadinessReport``."""
    cases = bundle.cases
    diag = bundle.diagnostics
    thresholds = policy.thresholds

    total_tests = len(cases)
    passed_tests = sum(1 for c in cases if c.outcome == "passed")
    failed_tests = sum(1 for c in cases if c.outcome == "failed")
    case_errors = sum(1 for c in cases if c.outcome == "error")
    errored_tests = max(case_errors, diag.suite_error_count)
    skipped_tests = sum(1 for c in cases if c.outcome == "skipped")

    present_set = {
        c.suite for c in cases if c.suite is not None and c.suite in policy.taxonomy.allowed_suites
    }
    present_suites = tuple(s for s in policy.taxonomy.allowed_suites if s in present_set)
    missing_suites = tuple(s for s in policy.taxonomy.required_suites if s not in present_set)

    gates: list[PolicyGateResult] = []

    # Gate 1: Artifact, runtime error & risk-metadata integrity
    integrity_problems: list[str] = []
    if diag.xml_errors:
        integrity_problems.extend(diag.xml_errors)
    if total_tests == 0 and not diag.xml_errors:
        integrity_problems.append("Zero test cases ingested across JUnit XML inputs.")
    if errored_tests > 0:
        integrity_problems.append(f"{errored_tests} collection/setup/runtime error(s) detected.")
    if diag.duplicate_nodeids:
        integrity_problems.append(
            f"{len(diag.duplicate_nodeids)} duplicate test nodeid(s): "
            f"{', '.join(diag.duplicate_nodeids[:3])}."
        )
    if diag.metadata_violations:
        integrity_problems.append(
            f"{len(diag.metadata_violations)} missing/invalid <properties> violation(s): "
            f"{', '.join(diag.metadata_violations[:3])}."
        )

    if integrity_problems:
        gates.append(
            PolicyGateResult(
                gate_id="G1_ARTIFACT_INTEGRITY",
                title="JUnit XML & Risk Metadata Integrity",
                status="fail",
                rationale=" ".join(integrity_problems),
            )
        )
    else:
        gates.append(
            PolicyGateResult(
                gate_id="G1_ARTIFACT_INTEGRITY",
                title="JUnit XML & Risk Metadata Integrity",
                status="pass",
                rationale=(
                    f"Ingested {total_tests} test(s) with complete suite/severity/area/flow "
                    "properties and zero collection/runtime errors."
                ),
            )
        )

    # Gate 2: Required suite coverage (unit, api, sql, ui)
    if missing_suites:
        missing_str = ", ".join(missing_suites)
        if require_all_suites:
            gates.append(
                PolicyGateResult(
                    gate_id="G2_REQUIRED_SUITES",
                    title="Required Test Suites Present",
                    status="fail",
                    rationale=f"Missing required test suite(s): {missing_str}.",
                )
            )
        else:
            gates.append(
                PolicyGateResult(
                    gate_id="G2_REQUIRED_SUITES",
                    title="Required Test Suites Present",
                    status="warn",
                    rationale=(
                        f"Partial suite run permitted (--allow-partial-suites); "
                        f"missing suite(s): {missing_str}."
                    ),
                )
            )
    else:
        gates.append(
            PolicyGateResult(
                gate_id="G2_REQUIRED_SUITES",
                title="Required Test Suites Present",
                status="pass",
                rationale=f"All required suites present: {', '.join(present_suites)}.",
            )
        )

    # Gate 3: Blocker & critical failures
    blocker_failures = [
        c.nodeid for c in cases if c.outcome == "failed" and c.severity == "blocker"
    ]
    critical_failures = [
        c.nodeid for c in cases if c.outcome == "failed" and c.severity == "critical"
    ]
    unclassified_failures = [
        c.nodeid
        for c in cases
        if c.outcome == "failed" and c.severity not in policy.taxonomy.allowed_severities
    ]
    if blocker_failures or critical_failures or unclassified_failures:
        gates.append(
            PolicyGateResult(
                gate_id="G3_BLOCKER_CRITICAL_FAILURES",
                title="Zero Blocker or Critical Failures",
                status="fail",
                rationale=(
                    f"blocker={len(blocker_failures)}, critical={len(critical_failures)}, "
                    f"unclassified={len(unclassified_failures)} failure(s) block release."
                ),
            )
        )
    else:
        gates.append(
            PolicyGateResult(
                gate_id="G3_BLOCKER_CRITICAL_FAILURES",
                title="Zero Blocker or Critical Failures",
                status="pass",
                rationale="Zero blocker or critical test failures.",
            )
        )

    # Gate 4: Major/minor failure & skipped-test budgets
    major_failures = sum(1 for c in cases if c.outcome == "failed" and c.severity == "major")
    minor_failures = sum(1 for c in cases if c.outcome == "failed" and c.severity == "minor")
    if (
        major_failures > thresholds.max_major_failures_for_warn
        or minor_failures > thresholds.max_minor_failures_for_warn
        or skipped_tests > thresholds.max_skipped_tests_for_warn
    ):
        gates.append(
            PolicyGateResult(
                gate_id="G4_NON_CRITICAL_BUDGET",
                title="Non-Critical Failure & Skipped Budget",
                status="fail",
                rationale=(
                    f"Exceeded warn budget: major={major_failures} "
                    f"(max {thresholds.max_major_failures_for_warn}), "
                    f"minor={minor_failures} (max {thresholds.max_minor_failures_for_warn}), "
                    f"skipped={skipped_tests} (max {thresholds.max_skipped_tests_for_warn})."
                ),
            )
        )
    elif major_failures > 0 or minor_failures > 0 or skipped_tests > 0:
        gates.append(
            PolicyGateResult(
                gate_id="G4_NON_CRITICAL_BUDGET",
                title="Non-Critical Failure & Skipped Budget",
                status="warn",
                rationale=(
                    f"Non-blocking residual risk within warn budget: "
                    f"major={major_failures}, minor={minor_failures}, skipped={skipped_tests}."
                ),
            )
        )
    else:
        gates.append(
            PolicyGateResult(
                gate_id="G4_NON_CRITICAL_BUDGET",
                title="Non-Critical Failure & Skipped Budget",
                status="pass",
                rationale="Zero major/minor test failures and zero skipped tests.",
            )
        )

    # Gate 5: Seeded fault matrix & app tree immutability
    if diag.fault_errors:
        gates.append(
            PolicyGateResult(
                gate_id="G5_FAULT_MATRIX",
                title="Seeded Fault Detection & App Immutability",
                status="fail",
                rationale=" ".join(diag.fault_errors),
            )
        )
    elif fault_matrix is None:
        if require_fault_matrix:
            gates.append(
                PolicyGateResult(
                    gate_id="G5_FAULT_MATRIX",
                    title="Seeded Fault Detection & App Immutability",
                    status="fail",
                    rationale=(
                        "Fault-matrix summary is required (--require-fault-matrix) but absent."
                    ),
                )
            )
        else:
            gates.append(
                PolicyGateResult(
                    gate_id="G5_FAULT_MATRIX",
                    title="Seeded Fault Detection & App Immutability",
                    status="warn",
                    rationale="Fault-matrix summary not supplied; detection rate unverified.",
                )
            )
    else:
        escaped_ids = [r.fault_id for r in fault_matrix.results if r.classification == "escaped"]
        invalid_ids = [
            r.fault_id
            for r in fault_matrix.results
            if r.classification in ("unrelated_failure", "unverified_baseline")
        ]
        fault_issues: list[str] = []
        if not fault_matrix.app_tree_unmodified:
            fault_issues.append("app_tree_unmodified=False (production app/ digest changed).")
        if fault_matrix.total_faults == 0:
            fault_issues.append("total_faults=0 in fault-matrix summary.")
        if escaped_ids:
            fault_issues.append(f"Escaped fault(s): {', '.join(escaped_ids)}.")
        if invalid_ids:
            fault_issues.append(f"Unrelated/unverified fault outcome(s): {', '.join(invalid_ids)}.")
        if fault_matrix.detection_rate < thresholds.min_fault_detection_rate:
            fault_issues.append(
                f"detection_rate={fault_matrix.detection_rate:.2%} < "
                f"required {thresholds.min_fault_detection_rate:.2%}."
            )

        if fault_issues:
            gates.append(
                PolicyGateResult(
                    gate_id="G5_FAULT_MATRIX",
                    title="Seeded Fault Detection & App Immutability",
                    status="fail",
                    rationale=" ".join(fault_issues),
                )
            )
        else:
            gates.append(
                PolicyGateResult(
                    gate_id="G5_FAULT_MATRIX",
                    title="Seeded Fault Detection & App Immutability",
                    status="pass",
                    rationale=(
                        f"Caught {fault_matrix.caught_count}/{fault_matrix.total_faults} "
                        f"({fault_matrix.detection_rate:.2%}) with app_tree_unmodified=True."
                    ),
                )
            )

    # Gate 6: Historical flakiness (genuine only; flaky_demo isolated)
    genuine_flaky = flaky_summary.genuine_flaky_tests
    high_sev_flaky = [f.nodeid for f in genuine_flaky if f.severity in ("blocker", "critical")]
    if high_sev_flaky or len(genuine_flaky) > thresholds.max_flaky_tests_for_warn:
        gates.append(
            PolicyGateResult(
                gate_id="G6_FLAKINESS",
                title="Historical Test Stability",
                status="fail",
                rationale=(
                    f"{len(genuine_flaky)} genuine flaky test(s) detected across "
                    f"{flaky_summary.window_runs_inspected} run(s) "
                    f"(blocker/critical flaky={len(high_sev_flaky)}, "
                    f"max warn={thresholds.max_flaky_tests_for_warn})."
                ),
            )
        )
    elif genuine_flaky:
        gates.append(
            PolicyGateResult(
                gate_id="G6_FLAKINESS",
                title="Historical Test Stability",
                status="warn",
                rationale=(
                    f"{len(genuine_flaky)} non-critical genuine flaky test(s) detected: "
                    f"{', '.join(f.nodeid for f in genuine_flaky)}."
                ),
            )
        )
    else:
        demo_note = (
            f" ({len(flaky_summary.demo_flaky_tests)} isolated flaky_demo test(s) excluded)."
            if flaky_summary.demo_flaky_tests
            else "."
        )
        gates.append(
            PolicyGateResult(
                gate_id="G6_FLAKINESS",
                title="Historical Test Stability",
                status="pass",
                rationale=(
                    f"Zero genuine flaky tests across {flaky_summary.window_runs_inspected} "
                    f"inspected run(s){demo_note}"
                ),
            )
        )

    # Gate 7: Run-over-run comparison
    if comparison is None:
        gates.append(
            PolicyGateResult(
                gate_id="G7_HISTORICAL_COMPARISON",
                title="Run-over-Run Regression Check",
                status="pass",
                rationale="No prior historical run recorded; establishing baseline.",
            )
        )
    elif comparison.new_failures or comparison.score_delta < -thresholds.max_score_drop_for_go:
        gates.append(
            PolicyGateResult(
                gate_id="G7_HISTORICAL_COMPARISON",
                title="Run-over-Run Regression Check",
                status="warn",
                rationale=(
                    f"Compared against {comparison.previous_run_id}: "
                    f"score_delta={comparison.score_delta:+.2f}, "
                    f"new_failures={len(comparison.new_failures)}."
                ),
            )
        )
    else:
        gates.append(
            PolicyGateResult(
                gate_id="G7_HISTORICAL_COMPARISON",
                title="Run-over-Run Regression Check",
                status="pass",
                rationale=(
                    f"Compared against {comparison.previous_run_id}: "
                    f"score_delta={comparison.score_delta:+.2f}, "
                    f"fixed_tests={len(comparison.fixed_tests)}, zero new failures."
                ),
            )
        )

    # Gate 8: Overall readiness score threshold
    score = score_breakdown.readiness_score
    if score < thresholds.warn_min_score:
        gates.append(
            PolicyGateResult(
                gate_id="G8_READINESS_SCORE",
                title="Overall Readiness Score Threshold",
                status="fail",
                rationale=(
                    f"readiness_score={score:.2f} is below minimum warn threshold "
                    f"{thresholds.warn_min_score:.2f}."
                ),
            )
        )
    elif score < thresholds.go_min_score:
        gates.append(
            PolicyGateResult(
                gate_id="G8_READINESS_SCORE",
                title="Overall Readiness Score Threshold",
                status="warn",
                rationale=(
                    f"readiness_score={score:.2f} is in warn band "
                    f"[{thresholds.warn_min_score:.2f}, {thresholds.go_min_score:.2f})."
                ),
            )
        )
    else:
        gates.append(
            PolicyGateResult(
                gate_id="G8_READINESS_SCORE",
                title="Overall Readiness Score Threshold",
                status="pass",
                rationale=(
                    f"readiness_score={score:.2f} meets GO threshold "
                    f"(>= {thresholds.go_min_score:.2f})."
                ),
            )
        )

    fail_gates = [g for g in gates if g.status == "fail"]
    warn_gates = [g for g in gates if g.status == "warn"]

    if fail_gates:
        verdict: ReadinessVerdict = "NO_GO"
        failed_ids = ", ".join(g.gate_id for g in fail_gates)
        summary = (
            f"NO_GO (score {score:.2f}/100.00): {len(fail_gates)} blocking policy gate(s) "
            f"failed ({failed_ids})."
        )
    elif warn_gates:
        verdict = "GO_WITH_RISKS"
        warn_ids = ", ".join(g.gate_id for g in warn_gates)
        summary = (
            f"GO_WITH_RISKS (score {score:.2f}/100.00): zero blocking gates failed, "
            f"but {len(warn_gates)} warning gate(s) require sign-off ({warn_ids})."
        )
    else:
        verdict = "GO"
        summary = (
            f"GO (score {score:.2f}/100.00): all {len(gates)} policy gates passed across "
            f"{total_tests} tests."
        )

    failing_summaries = tuple(
        FailedTestSummary(
            nodeid=c.nodeid,
            outcome="error" if c.outcome == "error" else "failed",
            suite=c.suite,
            severity=c.severity,
            area=c.area,
            flow=c.flow,
            flaky_demo=c.flaky_demo,
            failure_message=c.failure_message,
        )
        for c in sorted(
            (case for case in cases if case.outcome in ("failed", "error")),
            key=lambda item: (
                0 if item.outcome == "error" else 1,
                _SEVERITY_SORT_RANK.get(item.severity, 4),
                item.nodeid,
            ),
        )
    )

    return ReadinessReport(
        run_id=run_id,
        generated_at_utc=generated_at_utc,
        verdict=verdict,
        readiness_score=score,
        summary=summary,
        total_tests=total_tests,
        passed_tests=passed_tests,
        failed_tests=failed_tests,
        errored_tests=errored_tests,
        skipped_tests=skipped_tests,
        present_suites=present_suites,
        missing_suites=missing_suites,
        gates=tuple(gates),
        failing_tests=failing_summaries,
        score_breakdown=score_breakdown,
        diagnostics=diag,
        fault_matrix=fault_matrix,
        flaky_summary=flaky_summary,
        comparison=comparison,
    )
