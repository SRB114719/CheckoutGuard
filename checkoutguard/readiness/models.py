"""Immutable schemas for JUnit XML ingestion, history, scoring, and release verdicts.

All fault evidence models enforce ``extra="forbid"`` and strict opaque ``FT-XX`` ID patterns
so git-ignored ``.private/`` answer-key descriptions can never enter reports or history.
"""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

OPAQUE_FAULT_ID_PATTERN = re.compile(r"^FT-\d{2,}$")

TestOutcome = Literal["passed", "failed", "error", "skipped"]
FailedTestOutcome = Literal["failed", "error"]
GateStatus = Literal["pass", "warn", "fail"]
ReadinessVerdict = Literal["GO", "GO_WITH_RISKS", "NO_GO"]
FaultClassification = Literal["caught", "escaped", "unrelated_failure", "unverified_baseline"]


class _StrictFrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class IngestedTestCase(_StrictFrozenModel):
    nodeid: str
    outcome: TestOutcome
    duration_seconds: float = Field(ge=0.0, default=0.0)
    suite: str | None = None
    severity: str | None = None
    area: str | None = None
    flow: str | None = None
    flaky_demo: bool = False
    failure_message: str = ""
    source_xml: str = ""


class IngestionDiagnostics(_StrictFrozenModel):
    xml_files: tuple[str, ...] = ()
    xml_errors: tuple[str, ...] = ()
    suite_error_count: int = Field(ge=0, default=0)
    duplicate_nodeids: tuple[str, ...] = ()
    metadata_violations: tuple[str, ...] = ()
    fault_errors: tuple[str, ...] = ()


class IngestedSuiteBundle(_StrictFrozenModel):
    cases: tuple[IngestedTestCase, ...] = ()
    diagnostics: IngestionDiagnostics = Field(default_factory=IngestionDiagnostics)


class OpaqueFaultEntry(_StrictFrozenModel):
    fault_id: str
    classification: FaultClassification
    baseline_verified: bool
    caught_by: tuple[str, ...] = ()
    failed_tests: tuple[str, ...] = ()
    errored_tests: tuple[str, ...] = ()
    skipped_linked_tests: tuple[str, ...] = ()

    @field_validator("fault_id")
    @classmethod
    def _validate_opaque_fault_id(cls, value: str) -> str:
        if not OPAQUE_FAULT_ID_PATTERN.match(value):
            raise ValueError(
                f"fault_id '{value}' violates opaque fault-ID format (expected FT-XX)."
            )
        return value


class FaultMatrixEvidence(_StrictFrozenModel):
    source_path: str
    total_faults: int = Field(ge=0)
    caught_count: int = Field(ge=0)
    escaped_count: int = Field(ge=0)
    unrelated_failure_count: int = Field(ge=0)
    unverified_baseline_count: int = Field(ge=0)
    detection_rate: float = Field(ge=0.0, le=1.0)
    app_tree_unmodified: bool
    results: tuple[OpaqueFaultEntry, ...] = ()


class BucketBreakdown(_StrictFrozenModel):
    name: str
    total: int = Field(ge=0)
    passed: int = Field(ge=0)
    failed: int = Field(ge=0)
    errored: int = Field(ge=0)
    skipped: int = Field(ge=0)
    blocker_failures: int = Field(ge=0, default=0)
    critical_failures: int = Field(ge=0, default=0)
    major_failures: int = Field(ge=0, default=0)
    minor_failures: int = Field(ge=0, default=0)
    risk_penalty: float = Field(ge=0.0, default=0.0)


class FlakyTestRecord(_StrictFrozenModel):
    nodeid: str
    severity: str | None = None
    area: str | None = None
    flow: str | None = None
    flaky_demo: bool = False
    window_outcomes: tuple[TestOutcome, ...] = ()
    flip_count: int = Field(ge=1)


class FlakySummary(_StrictFrozenModel):
    window_runs_inspected: int = Field(ge=0, default=0)
    genuine_flaky_tests: tuple[FlakyTestRecord, ...] = ()
    demo_flaky_tests: tuple[FlakyTestRecord, ...] = ()


class RunComparison(_StrictFrozenModel):
    previous_run_id: str
    previous_timestamp_utc: str
    previous_verdict: ReadinessVerdict
    previous_score: float
    score_delta: float
    new_failures: tuple[str, ...] = ()
    fixed_tests: tuple[str, ...] = ()
    previous_detection_rate: float | None = None
    detection_rate_delta: float | None = None


class ScoreBreakdown(_StrictFrozenModel):
    readiness_score: float = Field(ge=0.0, le=100.0)
    total_penalty: float = Field(ge=0.0)
    penalties_by_reason: dict[str, float] = Field(default_factory=dict)
    by_suite: tuple[BucketBreakdown, ...] = ()
    by_severity: tuple[BucketBreakdown, ...] = ()
    by_area: tuple[BucketBreakdown, ...] = ()
    by_flow: tuple[BucketBreakdown, ...] = ()


class PolicyGateResult(_StrictFrozenModel):
    gate_id: str
    title: str
    status: GateStatus
    rationale: str


class FailedTestSummary(_StrictFrozenModel):
    nodeid: str
    outcome: FailedTestOutcome
    suite: str | None = None
    severity: str | None = None
    area: str | None = None
    flow: str | None = None
    flaky_demo: bool = False
    failure_message: str = ""


class ReadinessReport(_StrictFrozenModel):
    schema_version: int = 1
    run_id: str
    generated_at_utc: str
    verdict: ReadinessVerdict
    readiness_score: float = Field(ge=0.0, le=100.0)
    summary: str
    total_tests: int = Field(ge=0)
    passed_tests: int = Field(ge=0)
    failed_tests: int = Field(ge=0)
    errored_tests: int = Field(ge=0)
    skipped_tests: int = Field(ge=0)
    present_suites: tuple[str, ...] = ()
    missing_suites: tuple[str, ...] = ()
    gates: tuple[PolicyGateResult, ...] = ()
    failing_tests: tuple[FailedTestSummary, ...] = ()
    score_breakdown: ScoreBreakdown
    diagnostics: IngestionDiagnostics
    fault_matrix: FaultMatrixEvidence | None = None
    flaky_summary: FlakySummary = Field(default_factory=FlakySummary)
    comparison: RunComparison | None = None
