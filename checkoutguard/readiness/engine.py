"""Release Readiness Engine pipeline and deterministic ``python -m readiness.engine`` CLI."""

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from readiness.compare import compare_with_previous_run
from readiness.decision import evaluate_policy_gates
from readiness.flaky import analyze_flakiness
from readiness.ingest import ingest_fault_matrix_summary, ingest_junit_xml_files
from readiness.models import FaultMatrixEvidence, IngestedSuiteBundle, ReadinessReport
from readiness.policy import PolicyConfigError, ReadinessPolicy, load_policy
from readiness.scoring import compute_score_breakdown
from readiness.store import ConflictPolicy, DuplicateRunIdError, ReadinessHistoryStore
from reporting.exporters import render_readiness_json, write_readiness_reports


def _normalize_timestamp_utc(timestamp_utc: str | None) -> str:
    if timestamp_utc is None:
        return datetime.now(UTC).isoformat()
    candidate = timestamp_utc.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    parsed = datetime.fromisoformat(candidate)
    if parsed.tzinfo is None:
        raise ValueError(
            "timestamp_utc must include an explicit timezone offset (e.g. Z or +00:00)."
        )
    return parsed.astimezone(UTC).isoformat()


def evaluate_release_readiness(
    *,
    junit_xml_paths: Sequence[Path],
    run_id: str = "local-run",
    timestamp_utc: str | None = None,
    fault_summary_path: Path | None = None,
    policy_path: Path | None = None,
    policy: ReadinessPolicy | None = None,
    history_db_path: Path | None = None,
    history_on_conflict: ConflictPolicy = "replace",
    require_all_suites: bool = True,
    require_fault_matrix: bool = False,
    json_out_path: Path | None = None,
    md_out_path: Path | None = None,
    html_out_path: Path | None = None,
) -> ReadinessReport:
    """Ingest JUnit XML + fault matrix, score risk, evaluate gates, and persist outputs."""
    active_policy = policy if policy is not None else load_policy(policy_path)
    normalized_ts = _normalize_timestamp_utc(timestamp_utc)

    bundle = ingest_junit_xml_files(junit_xml_paths, policy=active_policy)

    fault_matrix: FaultMatrixEvidence | None = None
    if fault_summary_path is not None:
        fault_matrix, fault_errors = ingest_fault_matrix_summary(fault_summary_path)
        if fault_errors:
            merged_diag = bundle.diagnostics.model_copy(update={"fault_errors": fault_errors})
            bundle = IngestedSuiteBundle(cases=bundle.cases, diagnostics=merged_diag)

    history_store = ReadinessHistoryStore(history_db_path) if history_db_path is not None else None

    flaky_summary = analyze_flakiness(
        bundle.cases,
        history_store=history_store,
        current_run_id=run_id,
        window_runs=active_policy.thresholds.flaky_window_runs,
    )
    score_breakdown = compute_score_breakdown(
        bundle=bundle,
        policy=active_policy,
        flaky_summary=flaky_summary,
        fault_matrix=fault_matrix,
    )
    comparison = compare_with_previous_run(
        current_cases=bundle.cases,
        current_score=score_breakdown.readiness_score,
        current_fault_matrix=fault_matrix,
        history_store=history_store,
        current_run_id=run_id,
    )
    report = evaluate_policy_gates(
        run_id=run_id,
        generated_at_utc=normalized_ts,
        bundle=bundle,
        policy=active_policy,
        score_breakdown=score_breakdown,
        flaky_summary=flaky_summary,
        fault_matrix=fault_matrix,
        comparison=comparison,
        require_all_suites=require_all_suites,
        require_fault_matrix=require_fault_matrix,
    )

    report_json = render_readiness_json(report)
    if history_store is not None:
        history_store.record_run(
            report=report,
            cases=bundle.cases,
            report_json=report_json,
            on_conflict=history_on_conflict,
        )

    if json_out_path is not None or md_out_path is not None:
        write_readiness_reports(
            report,
            json_out_path=json_out_path,
            md_out_path=md_out_path,
        )

    if html_out_path is not None:
        from reporting.dashboard import write_dashboard_artifacts

        write_dashboard_artifacts(
            report,
            history_store=history_store,
            html_out_path=html_out_path,
        )

    return report


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "CheckoutGuard Release Readiness Engine (GO / GO_WITH_RISKS / NO_GO). "
            "Public reports strictly preserve opaque FT-XX fault IDs."
        )
    )
    parser.add_argument(
        "--junit-xml",
        action="append",
        dest="junit_xml_paths",
        type=Path,
        default=[],
        help="Path to a JUnit XML file (repeatable across unit/api/sql/ui suites).",
    )
    parser.add_argument(
        "--fault-summary",
        type=Path,
        default=None,
        help="Optional path to M6 fault_matrix_summary.json.",
    )
    parser.add_argument(
        "--policy",
        type=Path,
        default=None,
        help="Optional override path for policy.toml.",
    )
    parser.add_argument(
        "--history-db",
        type=Path,
        default=None,
        help="Optional SQLite history DB path for flaky detection and run comparison.",
    )
    parser.add_argument(
        "--history-on-conflict",
        choices=("replace", "error"),
        default="replace",
        help="Duplicate --run-id policy in --history-db (default: replace).",
    )
    parser.add_argument(
        "--run-id",
        default="local-run",
        help="Deterministic run identifier (default: local-run).",
    )
    parser.add_argument(
        "--timestamp-utc",
        default=None,
        help="Optional explicit ISO-8601 UTC timestamp for deterministic report output.",
    )
    parser.add_argument(
        "--allow-partial-suites",
        action="store_true",
        help="Downgrade missing required suites from NO_GO to GO_WITH_RISKS warning.",
    )
    parser.add_argument(
        "--require-fault-matrix",
        action="store_true",
        help="Treat missing --fault-summary as a blocking NO_GO gate failure.",
    )
    parser.add_argument(
        "--strict-warn",
        action="store_true",
        help="Return exit code 2 when verdict is GO_WITH_RISKS (default exits 0).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional output path for readiness_report.json.",
    )
    parser.add_argument(
        "--md-out",
        type=Path,
        default=None,
        help="Optional output path for readiness_report.md.",
    )
    parser.add_argument(
        "--html-out",
        type=Path,
        default=None,
        help="Optional output path for static HTML QA dashboard (index.html).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    try:
        report = evaluate_release_readiness(
            junit_xml_paths=tuple(args.junit_xml_paths),
            run_id=args.run_id,
            timestamp_utc=args.timestamp_utc,
            fault_summary_path=args.fault_summary,
            policy_path=args.policy,
            history_db_path=args.history_db,
            history_on_conflict=args.history_on_conflict,
            require_all_suites=not args.allow_partial_suites,
            require_fault_matrix=args.require_fault_matrix,
            json_out_path=args.json_out,
            md_out_path=args.md_out,
            html_out_path=args.html_out,
        )
    except (PolicyConfigError, DuplicateRunIdError, ValueError) as exc:
        print(f"Readiness Engine Error: {exc}", file=sys.stderr)
        return 1

    pass_count = sum(1 for g in report.gates if g.status == "pass")
    warn_count = sum(1 for g in report.gates if g.status == "warn")
    fail_count = sum(1 for g in report.gates if g.status == "fail")
    print(
        f"Verdict: {report.verdict} | score={report.readiness_score:.2f} | "
        f"tests={report.total_tests} | "
        f"gates={pass_count} pass, {warn_count} warn, {fail_count} fail"
    )

    if report.verdict == "NO_GO":
        return 1
    if report.verdict == "GO_WITH_RISKS" and args.strict_warn:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
