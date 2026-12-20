"""Rolling-window flaky-test detector separating genuine flakiness from flaky demos."""

from collections.abc import Sequence

from readiness.models import FlakySummary, FlakyTestRecord, IngestedTestCase, TestOutcome
from readiness.store import ReadinessHistoryStore


def _count_pass_fail_flips(outcomes: Sequence[TestOutcome]) -> int:
    """Count adjacent transitions between ``passed`` and ``failed``/``error`` (ignoring skips)."""
    effective = [
        "failed" if out in ("failed", "error") else "passed" for out in outcomes if out != "skipped"
    ]
    if len(effective) < 2:
        return 0
    return sum(1 for prev, curr in zip(effective, effective[1:], strict=False) if prev != curr)


def analyze_flakiness(
    current_cases: Sequence[IngestedTestCase],
    *,
    history_store: ReadinessHistoryStore | None,
    current_run_id: str,
    window_runs: int,
) -> FlakySummary:
    """Detect pass/fail oscillations across up to ``window_runs`` total runs.

    Tests marked with ``flaky_demo=True`` (either historically or in the current run)
    are reported exclusively under ``demo_flaky_tests`` so flaky-test demonstrations
    never distort genuine reliability statistics or policy verdicts.
    """
    if history_store is None or window_runs < 2:
        return FlakySummary(
            window_runs_inspected=1 if current_cases else 0,
            genuine_flaky_tests=(),
            demo_flaky_tests=(),
        )

    prior_count, history_map = history_store.get_recent_test_history(
        exclude_run_id=current_run_id,
        max_prior_runs=window_runs - 1,
    )
    total_inspected = prior_count + (1 if current_cases else 0)
    if prior_count == 0:
        return FlakySummary(
            window_runs_inspected=total_inspected,
            genuine_flaky_tests=(),
            demo_flaky_tests=(),
        )

    genuine: list[FlakyTestRecord] = []
    demos: list[FlakyTestRecord] = []

    for case in sorted(current_cases, key=lambda c: c.nodeid):
        prior_entries = history_map.get(case.nodeid, [])
        if not prior_entries:
            continue

        window_outcomes: tuple[TestOutcome, ...] = tuple(
            [*(entry.outcome for entry in prior_entries), case.outcome]
        )
        flips = _count_pass_fail_flips(window_outcomes)
        if flips < 1:
            continue

        is_demo = case.flaky_demo or any(entry.flaky_demo for entry in prior_entries)
        record = FlakyTestRecord(
            nodeid=case.nodeid,
            severity=case.severity,
            area=case.area,
            flow=case.flow,
            flaky_demo=is_demo,
            window_outcomes=window_outcomes,
            flip_count=flips,
        )
        if is_demo:
            demos.append(record)
        else:
            genuine.append(record)

    return FlakySummary(
        window_runs_inspected=total_inspected,
        genuine_flaky_tests=tuple(genuine),
        demo_flaky_tests=tuple(demos),
    )
