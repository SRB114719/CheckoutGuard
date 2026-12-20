"""SQLite run-history store for multi-run flaky detection, diffs, and M8 dashboard data.

Guardrails:
- Parent directories for ``db_path`` are created automatically before opening SQLite.
- Duplicate ``run_id`` writes are strictly deterministic: ``on_conflict="replace"`` performs
  an atomic transactional upsert (clearing and rewriting child rows so retries never duplicate
  data), while ``on_conflict="error"`` raises ``DuplicateRunIdError``.
- Only opaque fault IDs (``FT-XX``) are stored in ``fault_outcomes``.
"""

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from readiness.models import (
    OPAQUE_FAULT_ID_PATTERN,
    FaultClassification,
    FaultMatrixEvidence,
    IngestedTestCase,
    ReadinessReport,
    ReadinessVerdict,
    TestOutcome,
)

ConflictPolicy = Literal["replace", "error"]


class DuplicateRunIdError(ValueError):
    """Raised when ``on_conflict='error'`` and ``run_id`` already exists in ``runs``."""


@dataclass(frozen=True)
class StoredRunSnapshot:
    run_id: str
    generated_at_utc: str
    verdict: ReadinessVerdict
    readiness_score: float
    fault_detection_rate: float | None
    test_outcomes: dict[str, TestOutcome]


@dataclass(frozen=True)
class StoredTestHistoryEntry:
    run_id: str
    outcome: TestOutcome
    flaky_demo: bool


@dataclass(frozen=True)
class StoredRunHistoryRow:
    run_id: str
    generated_at_utc: str
    verdict: ReadinessVerdict
    readiness_score: float
    total_tests: int
    passed_tests: int
    failed_tests: int
    errored_tests: int
    skipped_tests: int
    genuine_evaluated_tests: int
    genuine_passed_tests: int
    fault_detection_rate: float | None
    app_tree_unmodified: bool | None


@dataclass(frozen=True)
class StoredFaultOutcomeRow:
    run_id: str
    fault_id: str
    classification: FaultClassification
    baseline_verified: bool


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    generated_at_utc TEXT NOT NULL,
    verdict TEXT NOT NULL,
    readiness_score REAL NOT NULL,
    total_tests INTEGER NOT NULL,
    passed_tests INTEGER NOT NULL,
    failed_tests INTEGER NOT NULL,
    errored_tests INTEGER NOT NULL,
    skipped_tests INTEGER NOT NULL,
    fault_detection_rate REAL,
    app_tree_unmodified INTEGER,
    report_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS test_outcomes (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    nodeid TEXT NOT NULL,
    outcome TEXT NOT NULL,
    suite TEXT,
    severity TEXT,
    area TEXT,
    flow TEXT,
    flaky_demo INTEGER NOT NULL DEFAULT 0,
    duration_seconds REAL NOT NULL DEFAULT 0.0,
    PRIMARY KEY (run_id, nodeid)
);

CREATE TABLE IF NOT EXISTS fault_outcomes (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    fault_id TEXT NOT NULL,
    classification TEXT NOT NULL,
    baseline_verified INTEGER NOT NULL,
    PRIMARY KEY (run_id, fault_id)
);

CREATE INDEX IF NOT EXISTS ix_runs_generated_at_utc ON runs(generated_at_utc);
"""


class ReadinessHistoryStore:
    """Deterministic SQLite persistence for release-readiness runs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            conn.commit()

    def record_run(
        self,
        *,
        report: ReadinessReport,
        cases: Sequence[IngestedTestCase],
        report_json: str,
        on_conflict: ConflictPolicy = "replace",
    ) -> None:
        """Persist ``report`` and per-test/fault outcomes atomically."""
        if on_conflict not in ("replace", "error"):
            raise ValueError(f"Unsupported on_conflict={on_conflict!r}")

        fault_matrix: FaultMatrixEvidence | None = report.fault_matrix
        if fault_matrix is not None:
            for entry in fault_matrix.results:
                if not OPAQUE_FAULT_ID_PATTERN.match(entry.fault_id):
                    raise ValueError(f"Refusing to persist non-opaque fault_id {entry.fault_id!r}")

        det_rate = fault_matrix.detection_rate if fault_matrix is not None else None
        app_unmod: int | None = (
            int(fault_matrix.app_tree_unmodified) if fault_matrix is not None else None
        )

        # Deduplicate cases by last occurrence if input had duplicate nodeids so PK never crashes.
        dedup_cases: dict[str, IngestedTestCase] = {}
        for case in cases:
            dedup_cases[case.nodeid] = case

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT 1 FROM runs WHERE run_id = ?",
                (report.run_id,),
            ).fetchone()
            if existing is not None and on_conflict == "error":
                raise DuplicateRunIdError(
                    f"Run ID '{report.run_id}' already exists in {self.db_path.as_posix()}."
                )

            conn.execute("DELETE FROM test_outcomes WHERE run_id = ?", (report.run_id,))
            conn.execute("DELETE FROM fault_outcomes WHERE run_id = ?", (report.run_id,))
            conn.execute(
                """
                INSERT INTO runs (
                    run_id,
                    generated_at_utc,
                    verdict,
                    readiness_score,
                    total_tests,
                    passed_tests,
                    failed_tests,
                    errored_tests,
                    skipped_tests,
                    fault_detection_rate,
                    app_tree_unmodified,
                    report_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    generated_at_utc = excluded.generated_at_utc,
                    verdict = excluded.verdict,
                    readiness_score = excluded.readiness_score,
                    total_tests = excluded.total_tests,
                    passed_tests = excluded.passed_tests,
                    failed_tests = excluded.failed_tests,
                    errored_tests = excluded.errored_tests,
                    skipped_tests = excluded.skipped_tests,
                    fault_detection_rate = excluded.fault_detection_rate,
                    app_tree_unmodified = excluded.app_tree_unmodified,
                    report_json = excluded.report_json
                """,
                (
                    report.run_id,
                    report.generated_at_utc,
                    report.verdict,
                    report.readiness_score,
                    report.total_tests,
                    report.passed_tests,
                    report.failed_tests,
                    report.errored_tests,
                    report.skipped_tests,
                    det_rate,
                    app_unmod,
                    report_json,
                ),
            )

            conn.executemany(
                """
                INSERT INTO test_outcomes (
                    run_id,
                    nodeid,
                    outcome,
                    suite,
                    severity,
                    area,
                    flow,
                    flaky_demo,
                    duration_seconds
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        report.run_id,
                        c.nodeid,
                        c.outcome,
                        c.suite,
                        c.severity,
                        c.area,
                        c.flow,
                        int(c.flaky_demo),
                        c.duration_seconds,
                    )
                    for c in dedup_cases.values()
                ],
            )

            if fault_matrix is not None:
                conn.executemany(
                    """
                    INSERT INTO fault_outcomes (
                        run_id,
                        fault_id,
                        classification,
                        baseline_verified
                    ) VALUES (?, ?, ?, ?)
                    """,
                    [
                        (
                            report.run_id,
                            entry.fault_id,
                            entry.classification,
                            int(entry.baseline_verified),
                        )
                        for entry in fault_matrix.results
                    ],
                )

            conn.commit()

    def get_previous_run(self, *, exclude_run_id: str) -> StoredRunSnapshot | None:
        """Return the most recent stored run excluding ``exclude_run_id``."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT run_id, generated_at_utc, verdict, readiness_score, fault_detection_rate
                FROM runs
                WHERE run_id != ?
                ORDER BY generated_at_utc DESC, rowid DESC
                LIMIT 1
                """,
                (exclude_run_id,),
            ).fetchone()
            if row is None:
                return None

            prev_run_id = str(row["run_id"])
            outcome_rows = conn.execute(
                "SELECT nodeid, outcome FROM test_outcomes WHERE run_id = ?",
                (prev_run_id,),
            ).fetchall()
            outcomes: dict[str, TestOutcome] = {
                str(r["nodeid"]): r["outcome"] for r in outcome_rows
            }
            det_rate = (
                float(row["fault_detection_rate"])
                if row["fault_detection_rate"] is not None
                else None
            )
            return StoredRunSnapshot(
                run_id=prev_run_id,
                generated_at_utc=str(row["generated_at_utc"]),
                verdict=row["verdict"],
                readiness_score=float(row["readiness_score"]),
                fault_detection_rate=det_rate,
                test_outcomes=outcomes,
            )

    def get_recent_test_history(
        self,
        *,
        exclude_run_id: str,
        max_prior_runs: int,
    ) -> tuple[int, dict[str, list[StoredTestHistoryEntry]]]:
        """Return ``(prior_run_count, {nodeid: [oldest..newest entries]})``."""
        if max_prior_runs <= 0:
            return 0, {}

        with self._connect() as conn:
            run_rows = conn.execute(
                """
                SELECT run_id
                FROM runs
                WHERE run_id != ?
                ORDER BY generated_at_utc DESC, rowid DESC
                LIMIT ?
                """,
                (exclude_run_id, max_prior_runs),
            ).fetchall()
            if not run_rows:
                return 0, {}

            # Chronological order: oldest -> newest
            chronological_run_ids = [str(r["run_id"]) for r in reversed(run_rows)]
            placeholders = ",".join("?" for _ in chronological_run_ids)
            outcome_rows = conn.execute(
                f"""
                SELECT run_id, nodeid, outcome, flaky_demo
                FROM test_outcomes
                WHERE run_id IN ({placeholders})
                """,
                chronological_run_ids,
            ).fetchall()

        by_run_and_node: dict[tuple[str, str], tuple[TestOutcome, bool]] = {
            (str(r["run_id"]), str(r["nodeid"])): (r["outcome"], bool(r["flaky_demo"]))
            for r in outcome_rows
        }
        all_nodeids = sorted({nodeid for (_, nodeid) in by_run_and_node})

        history_map: dict[str, list[StoredTestHistoryEntry]] = {}
        for nodeid in all_nodeids:
            seq: list[StoredTestHistoryEntry] = []
            for rid in chronological_run_ids:
                item = by_run_and_node.get((rid, nodeid))
                if item is not None:
                    seq.append(
                        StoredTestHistoryEntry(
                            run_id=rid,
                            outcome=item[0],
                            flaky_demo=item[1],
                        )
                    )
            if seq:
                history_map[nodeid] = seq

        return len(chronological_run_ids), history_map

    def get_latest_report_json(self) -> str | None:
        """Return ``report_json`` for the most recent stored run, or ``None`` if empty."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT report_json
                FROM runs
                ORDER BY generated_at_utc DESC, rowid DESC
                LIMIT 1
                """
            ).fetchone()
            return str(row["report_json"]) if row is not None else None

    def list_run_history(self, *, limit: int = 20) -> tuple[StoredRunHistoryRow, ...]:
        """Return up to ``limit`` most recent runs in chronological (oldest -> newest) order."""
        if limit <= 0:
            return ()

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    r.run_id,
                    r.generated_at_utc,
                    r.verdict,
                    r.readiness_score,
                    r.total_tests,
                    r.passed_tests,
                    r.failed_tests,
                    r.errored_tests,
                    r.skipped_tests,
                    r.fault_detection_rate,
                    r.app_tree_unmodified,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN t.nodeid IS NOT NULL
                                 AND t.flaky_demo = 0
                                 AND t.outcome != 'skipped'
                                THEN 1
                                ELSE 0
                            END
                        ),
                        0
                    ) AS genuine_evaluated_tests,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN t.nodeid IS NOT NULL
                                 AND t.flaky_demo = 0
                                 AND t.outcome = 'passed'
                                THEN 1
                                ELSE 0
                            END
                        ),
                        0
                    ) AS genuine_passed_tests
                FROM runs AS r
                LEFT JOIN test_outcomes AS t ON t.run_id = r.run_id
                GROUP BY r.run_id
                ORDER BY r.generated_at_utc DESC, r.rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        if not rows:
            return ()

        chronological: list[StoredRunHistoryRow] = []
        for row in reversed(rows):
            det_rate = (
                float(row["fault_detection_rate"])
                if row["fault_detection_rate"] is not None
                else None
            )
            app_unmod = (
                bool(int(row["app_tree_unmodified"]))
                if row["app_tree_unmodified"] is not None
                else None
            )
            chronological.append(
                StoredRunHistoryRow(
                    run_id=str(row["run_id"]),
                    generated_at_utc=str(row["generated_at_utc"]),
                    verdict=row["verdict"],
                    readiness_score=float(row["readiness_score"]),
                    total_tests=int(row["total_tests"]),
                    passed_tests=int(row["passed_tests"]),
                    failed_tests=int(row["failed_tests"]),
                    errored_tests=int(row["errored_tests"]),
                    skipped_tests=int(row["skipped_tests"]),
                    genuine_evaluated_tests=int(row["genuine_evaluated_tests"]),
                    genuine_passed_tests=int(row["genuine_passed_tests"]),
                    fault_detection_rate=det_rate,
                    app_tree_unmodified=app_unmod,
                )
            )
        return tuple(chronological)

    def get_fault_history(
        self,
        *,
        run_ids: Sequence[str],
    ) -> dict[str, dict[str, StoredFaultOutcomeRow]]:
        """Return ``{fault_id: {run_id: StoredFaultOutcomeRow}}`` for opaque ``FT-XX`` IDs."""
        if not run_ids:
            return {}

        placeholders = ",".join("?" for _ in run_ids)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT run_id, fault_id, classification, baseline_verified
                FROM fault_outcomes
                WHERE run_id IN ({placeholders})
                ORDER BY fault_id ASC
                """,
                list(run_ids),
            ).fetchall()

        matrix: dict[str, dict[str, StoredFaultOutcomeRow]] = {}
        for row in rows:
            fid = str(row["fault_id"])
            if not OPAQUE_FAULT_ID_PATTERN.match(fid):
                raise ValueError(f"Non-opaque fault_id stored in fault_outcomes: {fid!r}")
            rid = str(row["run_id"])
            matrix.setdefault(fid, {})[rid] = StoredFaultOutcomeRow(
                run_id=rid,
                fault_id=fid,
                classification=row["classification"],
                baseline_verified=bool(int(row["baseline_verified"])),
            )
        return matrix
