"""Deterministic severity-weighted readiness scoring and suite/area/flow breakdowns."""

from collections.abc import Iterable, Sequence

from readiness.models import (
    BucketBreakdown,
    FaultMatrixEvidence,
    FlakySummary,
    IngestedSuiteBundle,
    IngestedTestCase,
    ScoreBreakdown,
)
from readiness.policy import ReadinessPolicy, WeightsPolicy


def _case_penalty(case: IngestedTestCase, weights: WeightsPolicy) -> float:
    if case.outcome == "error":
        return weights.test_error
    if case.outcome == "skipped":
        return weights.skipped_test
    if case.outcome == "failed":
        if case.severity == "blocker":
            return weights.blocker_failure
        if case.severity == "critical":
            return weights.critical_failure
        if case.severity == "major":
            return weights.major_failure
        if case.severity == "minor":
            return weights.minor_failure
        return weights.blocker_failure
    return 0.0


def _build_buckets(
    cases: Sequence[IngestedTestCase],
    *,
    ordered_keys: Iterable[str],
    extractor: str,
    weights: WeightsPolicy,
    include_empty: bool,
) -> tuple[BucketBreakdown, ...]:
    grouped: dict[str, list[IngestedTestCase]] = {key: [] for key in ordered_keys}
    for case in cases:
        raw_key = getattr(case, extractor)
        bucket_key = raw_key if raw_key in grouped else "unknown"
        grouped.setdefault(bucket_key, []).append(case)

    buckets: list[BucketBreakdown] = []
    for name, items in grouped.items():
        if not items and not include_empty:
            continue
        passed = sum(1 for c in items if c.outcome == "passed")
        failed = sum(1 for c in items if c.outcome == "failed")
        errored = sum(1 for c in items if c.outcome == "error")
        skipped = sum(1 for c in items if c.outcome == "skipped")
        blocker_f = sum(1 for c in items if c.outcome == "failed" and c.severity == "blocker")
        critical_f = sum(1 for c in items if c.outcome == "failed" and c.severity == "critical")
        major_f = sum(1 for c in items if c.outcome == "failed" and c.severity == "major")
        minor_f = sum(1 for c in items if c.outcome == "failed" and c.severity == "minor")
        penalty = round(sum(_case_penalty(c, weights) for c in items), 2)
        buckets.append(
            BucketBreakdown(
                name=name,
                total=len(items),
                passed=passed,
                failed=failed,
                errored=errored,
                skipped=skipped,
                blocker_failures=blocker_f,
                critical_failures=critical_f,
                major_failures=major_f,
                minor_failures=minor_f,
                risk_penalty=penalty,
            )
        )
    return tuple(buckets)


def compute_score_breakdown(
    *,
    bundle: IngestedSuiteBundle,
    policy: ReadinessPolicy,
    flaky_summary: FlakySummary,
    fault_matrix: FaultMatrixEvidence | None,
) -> ScoreBreakdown:
    """Calculate the ``0.00``–``100.00`` readiness score and multi-dimensional breakdowns."""
    weights = policy.weights
    diag = bundle.diagnostics
    cases = bundle.cases

    if diag.xml_errors or not cases:
        return ScoreBreakdown(
            readiness_score=0.0,
            total_penalty=100.0,
            penalties_by_reason={"xml_ingestion_error": 100.0},
            by_suite=(),
            by_severity=(),
            by_area=(),
            by_flow=(),
        )

    blocker_failed = sum(1 for c in cases if c.outcome == "failed" and c.severity == "blocker")
    critical_failed = sum(1 for c in cases if c.outcome == "failed" and c.severity == "critical")
    major_failed = sum(1 for c in cases if c.outcome == "failed" and c.severity == "major")
    minor_failed = sum(1 for c in cases if c.outcome == "failed" and c.severity == "minor")
    unknown_sev_failed = sum(
        1
        for c in cases
        if c.outcome == "failed" and c.severity not in policy.taxonomy.allowed_severities
    )

    case_errors = sum(1 for c in cases if c.outcome == "error")
    effective_errors = max(case_errors, diag.suite_error_count)
    skipped_count = sum(1 for c in cases if c.outcome == "skipped")
    metadata_issue_count = len(diag.metadata_violations) + len(diag.duplicate_nodeids)
    genuine_flaky_count = len(flaky_summary.genuine_flaky_tests)

    penalties: dict[str, float] = {}

    def _add(reason: str, amount: float) -> None:
        rounded = round(amount, 2)
        if rounded > 0.0:
            penalties[reason] = rounded

    _add("blocker_failures", (blocker_failed + unknown_sev_failed) * weights.blocker_failure)
    _add("critical_failures", critical_failed * weights.critical_failure)
    _add("major_failures", major_failed * weights.major_failure)
    _add("minor_failures", minor_failed * weights.minor_failure)
    _add("test_errors", effective_errors * weights.test_error)
    _add("skipped_tests", skipped_count * weights.skipped_test)
    _add("metadata_violations", metadata_issue_count * weights.missing_metadata)
    _add("genuine_flaky_tests", genuine_flaky_count * weights.genuine_flaky_test)

    if diag.fault_errors:
        _add("fault_matrix_ingestion_error", 100.0)
    elif fault_matrix is not None:
        if not fault_matrix.app_tree_unmodified:
            _add("app_tree_modified", 100.0)
        unhealthy_faults = (
            fault_matrix.escaped_count
            + fault_matrix.unrelated_failure_count
            + fault_matrix.unverified_baseline_count
        )
        _add("uncaught_or_invalid_faults", unhealthy_faults * weights.escaped_fault)

    total_penalty = round(sum(penalties.values()), 2)
    readiness_score = round(max(0.0, 100.0 - total_penalty), 2)

    by_suite = _build_buckets(
        cases,
        ordered_keys=policy.taxonomy.allowed_suites,
        extractor="suite",
        weights=weights,
        include_empty=True,
    )
    by_severity = _build_buckets(
        cases,
        ordered_keys=policy.taxonomy.allowed_severities,
        extractor="severity",
        weights=weights,
        include_empty=True,
    )
    by_area = _build_buckets(
        cases,
        ordered_keys=policy.taxonomy.allowed_areas,
        extractor="area",
        weights=weights,
        include_empty=False,
    )
    by_flow = _build_buckets(
        cases,
        ordered_keys=policy.taxonomy.allowed_flows,
        extractor="flow",
        weights=weights,
        include_empty=False,
    )

    return ScoreBreakdown(
        readiness_score=readiness_score,
        total_penalty=total_penalty,
        penalties_by_reason=penalties,
        by_suite=by_suite,
        by_severity=by_severity,
        by_area=by_area,
        by_flow=by_flow,
    )
