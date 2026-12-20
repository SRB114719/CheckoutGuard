"""Run-over-run comparison against the previous recorded run in SQLite history."""

from collections.abc import Sequence

from readiness.models import FaultMatrixEvidence, IngestedTestCase, RunComparison
from readiness.store import ReadinessHistoryStore


def compare_with_previous_run(
    *,
    current_cases: Sequence[IngestedTestCase],
    current_score: float,
    current_fault_matrix: FaultMatrixEvidence | None,
    history_store: ReadinessHistoryStore | None,
    current_run_id: str,
) -> RunComparison | None:
    """Compute score delta, new failures, fixed tests, and detection-rate delta vs prior run."""
    if history_store is None:
        return None

    previous = history_store.get_previous_run(exclude_run_id=current_run_id)
    if previous is None:
        return None

    new_failures: list[str] = []
    fixed_tests: list[str] = []

    for case in sorted(current_cases, key=lambda c: c.nodeid):
        prev_outcome = previous.test_outcomes.get(case.nodeid)
        if prev_outcome is None:
            continue
        curr_bad = case.outcome in ("failed", "error")
        prev_bad = prev_outcome in ("failed", "error")
        if curr_bad and prev_outcome == "passed":
            new_failures.append(case.nodeid)
        elif case.outcome == "passed" and prev_bad:
            fixed_tests.append(case.nodeid)

    det_delta: float | None = None
    if current_fault_matrix is not None and previous.fault_detection_rate is not None:
        det_delta = round(
            current_fault_matrix.detection_rate - previous.fault_detection_rate,
            4,
        )

    return RunComparison(
        previous_run_id=previous.run_id,
        previous_timestamp_utc=previous.generated_at_utc,
        previous_verdict=previous.verdict,
        previous_score=previous.readiness_score,
        score_delta=round(current_score - previous.readiness_score, 2),
        new_failures=tuple(new_failures),
        fixed_tests=tuple(fixed_tests),
        previous_detection_rate=previous.fault_detection_rate,
        detection_rate_delta=det_delta,
    )
