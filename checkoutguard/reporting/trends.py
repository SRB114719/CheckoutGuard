"""Deterministic multi-run trend aggregation and SVG chart geometry for the M8 QA dashboard.

Guardrails:
- Handles zero-run, single-run, and multi-run histories without division-by-zero errors.
- Keeps ``flaky_demo`` tests excluded from ``rolling_genuine_pass_rate_pct``.
- Produces pure numeric SVG coordinates and raw text fields so Jinja2 ``autoescape=True``
  escapes every dynamic label and ``<title>`` inside HTML and inline ``<svg>``.
- Enforces strict ``extra="forbid"`` and opaque ``FT-XX`` IDs across all heatmap models.
"""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from readiness.models import (
    OPAQUE_FAULT_ID_PATTERN,
    BucketBreakdown,
    ReadinessReport,
    ReadinessVerdict,
)
from readiness.store import ReadinessHistoryStore, StoredFaultOutcomeRow, StoredRunHistoryRow

HeatmapCellStatus = Literal[
    "caught",
    "escaped",
    "unrelated_failure",
    "unverified_baseline",
    "not_run",
]


class _StrictFrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SvgTrendPoint(_StrictFrozenModel):
    index: int = Field(ge=0)
    run_id: str
    timestamp_utc: str
    verdict: ReadinessVerdict
    value: float
    x: float
    y: float
    tooltip: str


class SvgChartModel(_StrictFrozenModel):
    width: int = 640
    height: int = 180
    pad_left: int = 44
    pad_right: int = 20
    pad_top: int = 18
    pad_bottom: int = 32
    y_min: float = 0.0
    y_max: float = 100.0
    go_threshold_y: float | None = None
    warn_threshold_y: float | None = None
    polyline_points: str = ""
    points: tuple[SvgTrendPoint, ...] = ()


class RunTrendPoint(_StrictFrozenModel):
    run_id: str
    generated_at_utc: str
    verdict: ReadinessVerdict
    readiness_score: float = Field(ge=0.0, le=100.0)
    total_tests: int = Field(ge=0)
    passed_tests: int = Field(ge=0)
    failed_tests: int = Field(ge=0)
    errored_tests: int = Field(ge=0)
    skipped_tests: int = Field(ge=0)
    genuine_pass_rate_pct: float = Field(ge=0.0, le=100.0)
    fault_detection_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    app_tree_unmodified: bool | None = None


class FaultHeatmapCell(_StrictFrozenModel):
    run_id: str
    classification: HeatmapCellStatus
    baseline_verified: bool | None = None


class FaultHeatmapRow(_StrictFrozenModel):
    fault_id: str
    cells: tuple[FaultHeatmapCell, ...] = ()

    @field_validator("fault_id")
    @classmethod
    def _validate_opaque_fault_id(cls, value: str) -> str:
        if not OPAQUE_FAULT_ID_PATTERN.match(value):
            raise ValueError(
                f"fault_id '{value}' violates opaque fault-ID format (expected FT-XX)."
            )
        return value


class BucketBarView(_StrictFrozenModel):
    name: str
    total: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    errored: int = Field(ge=0)
    skipped: int = Field(ge=0)
    pass_pct: float = Field(ge=0.0, le=100.0)
    fail_pct: float = Field(ge=0.0, le=100.0)
    skip_pct: float = Field(ge=0.0, le=100.0)
    risk_penalty: float = Field(ge=0.0)


class TrendSummary(_StrictFrozenModel):
    runs_count: int = Field(ge=0)
    go_runs: int = Field(ge=0)
    warn_runs: int = Field(ge=0)
    no_go_runs: int = Field(ge=0)
    latest_score: float = Field(ge=0.0, le=100.0)
    min_score: float = Field(ge=0.0, le=100.0)
    max_score: float = Field(ge=0.0, le=100.0)
    average_score: float = Field(ge=0.0, le=100.0)
    rolling_genuine_pass_rate_pct: float = Field(ge=0.0, le=100.0)
    latest_fault_detection_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    runs: tuple[RunTrendPoint, ...] = ()
    score_chart: SvgChartModel = Field(default_factory=SvgChartModel)
    detection_chart: SvgChartModel = Field(default_factory=SvgChartModel)
    fault_heatmap_run_ids: tuple[str, ...] = ()
    fault_heatmap_rows: tuple[FaultHeatmapRow, ...] = ()


class DashboardPayload(_StrictFrozenModel):
    schema_version: Literal[1] = 1
    report: ReadinessReport
    trend_summary: TrendSummary
    suite_bars: tuple[BucketBarView, ...] = ()
    severity_bars: tuple[BucketBarView, ...] = ()
    area_bars: tuple[BucketBarView, ...] = ()
    flow_bars: tuple[BucketBarView, ...] = ()


def _value_to_svg_y(
    value: float,
    *,
    y_min: float,
    y_max: float,
    pad_top: int,
    plot_height: float,
) -> float:
    span = y_max - y_min
    if span <= 0.0:
        return round(pad_top + plot_height / 2.0, 2)
    clamped = min(max(value, y_min), y_max)
    ratio = (clamped - y_min) / span
    return round(pad_top + plot_height * (1.0 - ratio), 2)


def build_svg_chart(
    samples: Sequence[tuple[str, str, ReadinessVerdict, float, str]],
    *,
    go_threshold: float | None = None,
    warn_threshold: float | None = None,
    width: int = 640,
    height: int = 180,
) -> SvgChartModel:
    """Build deterministic SVG chart coordinates safely for 0, 1, or N samples."""
    pad_left = 44
    pad_right = 20
    pad_top = 18
    pad_bottom = 32
    y_min = 0.0
    y_max = 100.0
    plot_width = float(max(width - pad_left - pad_right, 1))
    plot_height = float(max(height - pad_top - pad_bottom, 1))

    go_y = (
        _value_to_svg_y(
            go_threshold,
            y_min=y_min,
            y_max=y_max,
            pad_top=pad_top,
            plot_height=plot_height,
        )
        if go_threshold is not None
        else None
    )
    warn_y = (
        _value_to_svg_y(
            warn_threshold,
            y_min=y_min,
            y_max=y_max,
            pad_top=pad_top,
            plot_height=plot_height,
        )
        if warn_threshold is not None
        else None
    )

    count = len(samples)
    if count == 0:
        return SvgChartModel(
            width=width,
            height=height,
            pad_left=pad_left,
            pad_right=pad_right,
            pad_top=pad_top,
            pad_bottom=pad_bottom,
            y_min=y_min,
            y_max=y_max,
            go_threshold_y=go_y,
            warn_threshold_y=warn_y,
            polyline_points="",
            points=(),
        )

    pts: list[SvgTrendPoint] = []
    for idx, (run_id, ts_utc, verdict, val, unit_suffix) in enumerate(samples):
        if count == 1:
            x_coord = round(pad_left + plot_width / 2.0, 2)
        else:
            x_coord = round(pad_left + (plot_width * idx) / (count - 1), 2)
        y_coord = _value_to_svg_y(
            val,
            y_min=y_min,
            y_max=y_max,
            pad_top=pad_top,
            plot_height=plot_height,
        )
        pts.append(
            SvgTrendPoint(
                index=idx,
                run_id=run_id,
                timestamp_utc=ts_utc,
                verdict=verdict,
                value=round(val, 2),
                x=x_coord,
                y=y_coord,
                tooltip=f"{run_id} ({verdict}): {val:.2f}{unit_suffix} at {ts_utc}",
            )
        )

    poly = " ".join(f"{p.x:.2f},{p.y:.2f}" for p in pts)
    return SvgChartModel(
        width=width,
        height=height,
        pad_left=pad_left,
        pad_right=pad_right,
        pad_top=pad_top,
        pad_bottom=pad_bottom,
        y_min=y_min,
        y_max=y_max,
        go_threshold_y=go_y,
        warn_threshold_y=warn_y,
        polyline_points=poly,
        points=tuple(pts),
    )


def _build_bucket_bars(buckets: Sequence[BucketBreakdown]) -> tuple[BucketBarView, ...]:
    views: list[BucketBarView] = []
    for b in buckets:
        if b.total <= 0:
            pass_pct = 0.0
            fail_pct = 0.0
            skip_pct = 0.0
        else:
            pass_pct = round((b.passed / b.total) * 100.0, 2)
            fail_pct = round(((b.failed + b.errored) / b.total) * 100.0, 2)
            skip_pct = round(max(0.0, 100.0 - pass_pct - fail_pct), 2)
        views.append(
            BucketBarView(
                name=b.name,
                total=b.total,
                passed=b.passed,
                failed=b.failed,
                errored=b.errored,
                skipped=b.skipped,
                pass_pct=pass_pct,
                fail_pct=fail_pct,
                skip_pct=skip_pct,
                risk_penalty=b.risk_penalty,
            )
        )
    return tuple(views)


def _row_from_report(report: ReadinessReport) -> StoredRunHistoryRow:
    demo_count = len(report.flaky_summary.demo_flaky_tests)
    evaluated = max(report.total_tests - report.skipped_tests, 0)
    genuine_eval = max(evaluated - demo_count, 0)
    demo_failed = sum(1 for f in report.failing_tests if f.flaky_demo)
    demo_passed = max(demo_count - demo_failed, 0)
    genuine_pass = min(max(report.passed_tests - demo_passed, 0), genuine_eval)
    det_rate = report.fault_matrix.detection_rate if report.fault_matrix is not None else None
    app_unmod = report.fault_matrix.app_tree_unmodified if report.fault_matrix is not None else None
    return StoredRunHistoryRow(
        run_id=report.run_id,
        generated_at_utc=report.generated_at_utc,
        verdict=report.verdict,
        readiness_score=report.readiness_score,
        total_tests=report.total_tests,
        passed_tests=report.passed_tests,
        failed_tests=report.failed_tests,
        errored_tests=report.errored_tests,
        skipped_tests=report.skipped_tests,
        genuine_evaluated_tests=genuine_eval,
        genuine_passed_tests=genuine_pass,
        fault_detection_rate=det_rate,
        app_tree_unmodified=app_unmod,
    )


def build_trend_summary(
    *,
    history_rows: Sequence[StoredRunHistoryRow],
    fault_history: dict[str, dict[str, StoredFaultOutcomeRow]] | None = None,
) -> TrendSummary:
    """Aggregate 0, 1, or N chronological run rows into a ``TrendSummary``."""
    active_fault_history = fault_history or {}
    if not history_rows:
        empty_score_chart = build_svg_chart((), go_threshold=90.0, warn_threshold=75.0)
        empty_det_chart = build_svg_chart((), go_threshold=100.0)
        return TrendSummary(
            runs_count=0,
            go_runs=0,
            warn_runs=0,
            no_go_runs=0,
            latest_score=0.0,
            min_score=0.0,
            max_score=0.0,
            average_score=0.0,
            rolling_genuine_pass_rate_pct=0.0,
            latest_fault_detection_pct=None,
            runs=(),
            score_chart=empty_score_chart,
            detection_chart=empty_det_chart,
            fault_heatmap_run_ids=(),
            fault_heatmap_rows=(),
        )

    trend_points: list[RunTrendPoint] = []
    score_samples: list[tuple[str, str, ReadinessVerdict, float, str]] = []
    det_samples: list[tuple[str, str, ReadinessVerdict, float, str]] = []

    total_genuine_eval = 0
    total_genuine_pass = 0

    for row in history_rows:
        if row.genuine_evaluated_tests > 0:
            gen_pct = round((row.genuine_passed_tests / row.genuine_evaluated_tests) * 100.0, 2)
            total_genuine_eval += row.genuine_evaluated_tests
            total_genuine_pass += row.genuine_passed_tests
        elif (row.total_tests - row.skipped_tests) > 0:
            denom = row.total_tests - row.skipped_tests
            gen_pct = round((row.passed_tests / denom) * 100.0, 2)
            total_genuine_eval += denom
            total_genuine_pass += row.passed_tests
        else:
            gen_pct = 0.0

        det_pct = (
            round(row.fault_detection_rate * 100.0, 2)
            if row.fault_detection_rate is not None
            else None
        )
        trend_points.append(
            RunTrendPoint(
                run_id=row.run_id,
                generated_at_utc=row.generated_at_utc,
                verdict=row.verdict,
                readiness_score=round(row.readiness_score, 2),
                total_tests=row.total_tests,
                passed_tests=row.passed_tests,
                failed_tests=row.failed_tests,
                errored_tests=row.errored_tests,
                skipped_tests=row.skipped_tests,
                genuine_pass_rate_pct=min(max(gen_pct, 0.0), 100.0),
                fault_detection_rate_pct=det_pct,
                app_tree_unmodified=row.app_tree_unmodified,
            )
        )
        score_samples.append(
            (row.run_id, row.generated_at_utc, row.verdict, row.readiness_score, "/100")
        )
        if det_pct is not None:
            det_samples.append((row.run_id, row.generated_at_utc, row.verdict, det_pct, "%"))

    scores = [p.readiness_score for p in trend_points]
    rolling_gen_pct = (
        round((total_genuine_pass / total_genuine_eval) * 100.0, 2)
        if total_genuine_eval > 0
        else 0.0
    )

    run_ids = tuple(p.run_id for p in trend_points)
    heatmap_rows: list[FaultHeatmapRow] = []
    for fid in sorted(active_fault_history):
        per_run = active_fault_history[fid]
        cells = tuple(
            FaultHeatmapCell(
                run_id=rid,
                classification=per_run[rid].classification if rid in per_run else "not_run",
                baseline_verified=(per_run[rid].baseline_verified if rid in per_run else None),
            )
            for rid in run_ids
        )
        heatmap_rows.append(FaultHeatmapRow(fault_id=fid, cells=cells))

    return TrendSummary(
        runs_count=len(trend_points),
        go_runs=sum(1 for p in trend_points if p.verdict == "GO"),
        warn_runs=sum(1 for p in trend_points if p.verdict == "GO_WITH_RISKS"),
        no_go_runs=sum(1 for p in trend_points if p.verdict == "NO_GO"),
        latest_score=trend_points[-1].readiness_score,
        min_score=min(scores),
        max_score=max(scores),
        average_score=round(sum(scores) / len(scores), 2),
        rolling_genuine_pass_rate_pct=min(max(rolling_gen_pct, 0.0), 100.0),
        latest_fault_detection_pct=trend_points[-1].fault_detection_rate_pct,
        runs=tuple(trend_points),
        score_chart=build_svg_chart(score_samples, go_threshold=90.0, warn_threshold=75.0),
        detection_chart=build_svg_chart(det_samples, go_threshold=100.0),
        fault_heatmap_run_ids=run_ids,
        fault_heatmap_rows=tuple(heatmap_rows),
    )


def build_dashboard_payload(
    report: ReadinessReport,
    *,
    history_store: ReadinessHistoryStore | None = None,
    history_limit: int = 20,
) -> DashboardPayload:
    """Combine ``report`` and optional SQLite history into a validated ``DashboardPayload``."""
    history_rows: list[StoredRunHistoryRow] = []
    fault_history: dict[str, dict[str, StoredFaultOutcomeRow]] = {}

    if history_store is not None and history_limit > 0:
        history_rows = list(history_store.list_run_history(limit=history_limit))

    # Ensure current report is present in the trend view even in standalone (--report-json) mode.
    existing_ids = {r.run_id for r in history_rows}
    if report.run_id not in existing_ids and history_limit > 0:
        history_rows.append(_row_from_report(report))
        if len(history_rows) > history_limit:
            history_rows = history_rows[-history_limit:]

    if history_store is not None and history_rows:
        fault_history = history_store.get_fault_history(run_ids=[r.run_id for r in history_rows])

    if report.fault_matrix is not None:
        for entry in report.fault_matrix.results:
            per_run = fault_history.setdefault(entry.fault_id, {})
            if report.run_id not in per_run:
                per_run[report.run_id] = StoredFaultOutcomeRow(
                    run_id=report.run_id,
                    fault_id=entry.fault_id,
                    classification=entry.classification,
                    baseline_verified=entry.baseline_verified,
                )

    trend_summary = build_trend_summary(
        history_rows=history_rows,
        fault_history=fault_history,
    )
    sb = report.score_breakdown
    return DashboardPayload(
        report=report,
        trend_summary=trend_summary,
        suite_bars=_build_bucket_bars(sb.by_suite),
        severity_bars=_build_bucket_bars(sb.by_severity),
        area_bars=_build_bucket_bars(sb.by_area),
        flow_bars=_build_bucket_bars(sb.by_flow),
    )
