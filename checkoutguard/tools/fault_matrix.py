"""Isolated temp-overlay seeded-fault matrix runner and JUnit XML evidence classifier.

Production ``checkoutguard/app/`` is never modified on disk: each single-fault run copies
``app/`` into an isolated temporary directory and installs a highest-priority
``sys.meta_path[0]`` finder via ``sitecustomize.py`` inside the subprocess.
"""

import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from tools.fault_catalog import FAULT_CATALOG, FAULTS_BY_ID, FaultSpec

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORTS_DIR = PROJECT_ROOT / "reports" / "fault_matrix"

TestOutcome = Literal["passed", "failed", "error", "skipped"]
FaultClassification = Literal["caught", "escaped", "unrelated_failure", "unverified_baseline"]

_SITECUSTOMIZE_TEMPLATE = """import os
import sys
from importlib.abc import MetaPathFinder
from importlib.machinery import PathFinder
from pathlib import Path

_OVERLAY_ROOT = Path({overlay_root!r})
os.environ["CHECKOUTGUARD_ACTIVE_OVERLAY"] = str(_OVERLAY_ROOT)


class _OverlayAppFinder(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "app":
            return PathFinder.find_spec(fullname, [str(_OVERLAY_ROOT)], target)
        if fullname.startswith("app."):
            parent_rel = fullname.rpartition(".")[0].replace(".", "/")
            return PathFinder.find_spec(fullname, [str(_OVERLAY_ROOT / parent_rel)], target)
        return None


sys.meta_path.insert(0, _OverlayAppFinder())
"""


@dataclass(frozen=True)
class ParsedTestCase:
    nodeid: str
    outcome: TestOutcome
    failure_text: str
    properties: dict[str, str]


@dataclass(frozen=True)
class ParsedJUnitReport:
    cases: tuple[ParsedTestCase, ...]
    suite_error_count: int

    @property
    def cases_by_nodeid(self) -> dict[str, ParsedTestCase]:
        return {case.nodeid: case for case in self.cases}


@dataclass(frozen=True)
class FaultRunResult:
    fault_id: str
    classification: FaultClassification
    baseline_verified: bool
    caught_by: tuple[str, ...]
    failed_tests: tuple[str, ...]
    errored_tests: tuple[str, ...]
    skipped_linked_tests: tuple[str, ...]
    junit_xml_path: str


@dataclass(frozen=True)
class FaultMatrixSummary:
    generated_at_utc: str
    total_faults: int
    caught_count: int
    escaped_count: int
    unrelated_failure_count: int
    unverified_baseline_count: int
    detection_rate: float
    app_tree_unmodified: bool
    results: tuple[FaultRunResult, ...]


def compute_app_tree_digest(app_dir: Path | None = None) -> str:
    """Compute a deterministic SHA-256 digest across every source file under ``app/``."""
    root = app_dir or (PROJECT_ROOT / "app")
    hasher = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        rel = path.relative_to(root).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(path.read_bytes())
        hasher.update(b"\0")
    return hasher.hexdigest()


def apply_fault_to_source(source: str, spec: FaultSpec) -> str:
    """Apply ``spec`` to ``source`` verifying exact single-occurrence match and Python syntax."""
    occurrences = source.count(spec.target_snippet)
    if occurrences != 1:
        raise ValueError(
            f"{spec.fault_id}: expected target_snippet once in {spec.rel_path}, "
            f"found {occurrences}."
        )
    mutated = source.replace(spec.target_snippet, spec.mutated_snippet, 1)
    if mutated == source:
        raise ValueError(f"{spec.fault_id}: mutated source is identical to original.")
    if spec.rel_path.endswith(".py"):
        ast.parse(mutated, filename=spec.rel_path)
    return mutated


def materialize_overlay(
    overlay_dir: Path, spec: FaultSpec | None, *, project_root: Path = PROJECT_ROOT
) -> Path:
    """Copy ``app/`` into ``overlay_dir/app``, optionally patch ``spec``, and install finder."""
    src_app = project_root / "app"
    dst_app = overlay_dir / "app"
    shutil.copytree(
        src_app,
        dst_app,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    if spec is not None:
        target_file = overlay_dir / spec.rel_path
        original = target_file.read_text(encoding="utf-8")
        mutated = apply_fault_to_source(original, spec)
        target_file.write_text(mutated, encoding="utf-8")

    sitecustomize_path = overlay_dir / "sitecustomize.py"
    sitecustomize_path.write_text(
        _SITECUSTOMIZE_TEMPLATE.format(overlay_root=str(overlay_dir.resolve())),
        encoding="utf-8",
    )
    return dst_app


def _reconstruct_nodeid(classname: str, name: str) -> str:
    if not classname:
        return name
    parts = classname.split(".")
    mod_idx = next(
        (idx for idx, seg in enumerate(parts) if seg.startswith("test_")),
        len(parts) - 1,
    )
    file_rel = "/".join(parts[: mod_idx + 1]) + ".py"
    class_segments = parts[mod_idx + 1 :]
    return "::".join([file_rel, *class_segments, name])


def parse_junit_xml(xml_path: Path) -> ParsedJUnitReport:
    """Parse a pytest JUnit XML artifact preserving outcomes, failure text, and ``<properties>``."""
    tree = ET.parse(xml_path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    suite_errors = sum(int(s.attrib.get("errors", "0")) for s in suites)

    cases: list[ParsedTestCase] = []
    for tc in root.iter("testcase"):
        nodeid = _reconstruct_nodeid(tc.attrib.get("classname", ""), tc.attrib.get("name", ""))
        props = {
            prop.attrib["name"]: prop.attrib.get("value", "")
            for prop in tc.findall("./properties/property")
            if "name" in prop.attrib
        }

        err_el = tc.find("error")
        fail_el = tc.find("failure")
        skip_el = tc.find("skipped")

        if err_el is not None:
            outcome: TestOutcome = "error"
            failure_text = ""
        elif fail_el is not None:
            outcome = "failed"
            msg = fail_el.attrib.get("message", "")
            body = fail_el.text or ""
            failure_text = f"{msg}\n{body}".strip()
        elif skip_el is not None:
            outcome = "skipped"
            failure_text = ""
        else:
            outcome = "passed"
            failure_text = ""

        cases.append(
            ParsedTestCase(
                nodeid=nodeid,
                outcome=outcome,
                failure_text=failure_text,
                properties=props,
            )
        )

    return ParsedJUnitReport(cases=tuple(cases), suite_error_count=suite_errors)


def classify_fault_run(
    spec: FaultSpec,
    *,
    baseline_report: ParsedJUnitReport,
    fault_report: ParsedJUnitReport,
    junit_xml_path: str = "",
) -> FaultRunResult:
    """Classify a single fault run strictly from baseline + fault JUnit XML reports.

    Rules:
    - Baseline must have zero failures/errors and every ``spec.linked_tests`` must have ``passed``
      (skipped/missing/failed baseline tests yield ``unverified_baseline``).
    - ``caught`` requires actual ``failed`` outcome (never ``skipped`` or ``error``), zero suite
      or test errors, at least one ``spec.linked_tests`` failing, and failure text matching
      ``spec.expected_failure_substrings``.
    """
    base_map = baseline_report.cases_by_nodeid
    baseline_clean = baseline_report.suite_error_count == 0 and all(
        c.outcome not in {"failed", "error"} for c in baseline_report.cases
    )
    linked_all_passed_on_baseline = all(
        ln in base_map and base_map[ln].outcome == "passed" for ln in spec.linked_tests
    )
    baseline_verified = baseline_clean and linked_all_passed_on_baseline

    fault_map = fault_report.cases_by_nodeid
    failed_tests = tuple(c.nodeid for c in fault_report.cases if c.outcome == "failed")
    errored_tests = tuple(c.nodeid for c in fault_report.cases if c.outcome == "error")
    skipped_linked = tuple(
        ln for ln in spec.linked_tests if ln not in fault_map or fault_map[ln].outcome == "skipped"
    )

    if not baseline_verified:
        return FaultRunResult(
            fault_id=spec.fault_id,
            classification="unverified_baseline",
            baseline_verified=False,
            caught_by=(),
            failed_tests=failed_tests,
            errored_tests=errored_tests,
            skipped_linked_tests=skipped_linked,
            junit_xml_path=junit_xml_path,
        )

    if fault_report.suite_error_count > 0 or errored_tests:
        return FaultRunResult(
            fault_id=spec.fault_id,
            classification="unrelated_failure",
            baseline_verified=True,
            caught_by=(),
            failed_tests=failed_tests,
            errored_tests=errored_tests,
            skipped_linked_tests=skipped_linked,
            junit_xml_path=junit_xml_path,
        )

    if not failed_tests:
        # Never classify skipped/missing linked tests as caught; if skipped, flag unrelated_failure.
        classification: FaultClassification = "unrelated_failure" if skipped_linked else "escaped"
        return FaultRunResult(
            fault_id=spec.fault_id,
            classification=classification,
            baseline_verified=True,
            caught_by=(),
            failed_tests=(),
            errored_tests=(),
            skipped_linked_tests=skipped_linked,
            junit_xml_path=junit_xml_path,
        )

    caught_by = tuple(
        c.nodeid
        for c in fault_report.cases
        if c.outcome == "failed"
        and c.nodeid in spec.linked_tests
        and any(token in c.failure_text for token in spec.expected_failure_substrings)
    )
    classification = "caught" if caught_by else "unrelated_failure"
    return FaultRunResult(
        fault_id=spec.fault_id,
        classification=classification,
        baseline_verified=True,
        caught_by=caught_by,
        failed_tests=failed_tests,
        errored_tests=(),
        skipped_linked_tests=skipped_linked,
        junit_xml_path=junit_xml_path,
    )


def _run_pytest_with_overlay(
    *,
    overlay_dir: Path | None,
    test_targets: tuple[str, ...],
    junit_xml_path: Path,
    project_root: Path = PROJECT_ROOT,
) -> ParsedJUnitReport:
    junit_xml_path.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    if overlay_dir is not None:
        existing_pp = env.get("PYTHONPATH", "")
        parts = [str(overlay_dir.resolve()), str(project_root.resolve())]
        if existing_pp:
            parts.append(existing_pp)
        env["PYTHONPATH"] = os.pathsep.join(parts)

    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        f"--junitxml={junit_xml_path}",
        *test_targets,
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(project_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if not junit_xml_path.is_file():
        raise RuntimeError(
            f"pytest did not produce JUnit XML at {junit_xml_path} "
            f"(exit={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return parse_junit_xml(junit_xml_path)


def run_fault_matrix(
    *,
    fault_ids: tuple[str, ...] | None = None,
    full_suite: bool = False,
    reports_dir: Path = DEFAULT_REPORTS_DIR,
    project_root: Path = PROJECT_ROOT,
) -> FaultMatrixSummary:
    """Execute baseline + one-fault-per-run matrix using zero-touch temp overlays."""
    selected_specs = (
        tuple(FAULTS_BY_ID[fid] for fid in fault_ids) if fault_ids is not None else FAULT_CATALOG
    )
    digest_before = compute_app_tree_digest(project_root / "app")

    if full_suite:
        baseline_targets: tuple[str, ...] = ("tests",)
    else:
        ordered_targets: list[str] = []
        for spec in selected_specs:
            for tgt in spec.default_test_targets:
                if tgt not in ordered_targets:
                    ordered_targets.append(tgt)
        baseline_targets = tuple(ordered_targets)

    baseline_xml = reports_dir / "baseline" / "junit.xml"
    baseline_report = _run_pytest_with_overlay(
        overlay_dir=None,
        test_targets=baseline_targets,
        junit_xml_path=baseline_xml,
        project_root=project_root,
    )

    results: list[FaultRunResult] = []
    for spec in selected_specs:
        fault_targets = ("tests",) if full_suite else spec.default_test_targets
        fault_xml = reports_dir / spec.fault_id / "junit.xml"
        with tempfile.TemporaryDirectory(prefix=f"cg_overlay_{spec.fault_id}_") as tmp_dir:
            overlay_path = Path(tmp_dir)
            materialize_overlay(overlay_path, spec, project_root=project_root)
            fault_report = _run_pytest_with_overlay(
                overlay_dir=overlay_path,
                test_targets=fault_targets,
                junit_xml_path=fault_xml,
                project_root=project_root,
            )

        rel_xml = (
            fault_xml.relative_to(project_root).as_posix()
            if fault_xml.is_relative_to(project_root)
            else fault_xml.as_posix()
        )
        results.append(
            classify_fault_run(
                spec,
                baseline_report=baseline_report,
                fault_report=fault_report,
                junit_xml_path=rel_xml,
            )
        )

    digest_after = compute_app_tree_digest(project_root / "app")
    app_unmodified = digest_before == digest_after

    total = len(results)
    caught = sum(1 for r in results if r.classification == "caught")
    escaped = sum(1 for r in results if r.classification == "escaped")
    unrelated = sum(1 for r in results if r.classification == "unrelated_failure")
    unverified = sum(1 for r in results if r.classification == "unverified_baseline")
    rate = round(caught / total, 4) if total > 0 else 0.0

    summary = FaultMatrixSummary(
        generated_at_utc=datetime.now(UTC).isoformat(),
        total_faults=total,
        caught_count=caught,
        escaped_count=escaped,
        unrelated_failure_count=unrelated,
        unverified_baseline_count=unverified,
        detection_rate=rate,
        app_tree_unmodified=app_unmodified,
        results=tuple(results),
    )

    reports_dir.mkdir(parents=True, exist_ok=True)
    summary_path = reports_dir / "fault_matrix_summary.json"
    summary_path.write_text(json.dumps(asdict(summary), indent=2), encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run CheckoutGuard isolated temp-overlay fault matrix (opaque IDs only)."
    )
    parser.add_argument(
        "--fault",
        action="append",
        dest="faults",
        help="Specific opaque fault ID(s) to run (e.g. --fault FT-01). Defaults to all.",
    )
    parser.add_argument(
        "--full-suite",
        action="store_true",
        help="Run the entire tests/ directory per fault instead of default targeted suites.",
    )
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=DEFAULT_REPORTS_DIR,
        help="Output directory for baseline/fault JUnit XML and summary JSON.",
    )
    args = parser.parse_args(argv)

    if args.faults:
        unknown = [f for f in args.faults if f not in FAULTS_BY_ID]
        if unknown:
            parser.error(f"Unknown fault ID(s): {', '.join(unknown)}")
        selected: tuple[str, ...] | None = tuple(args.faults)
    else:
        selected = None

    summary = run_fault_matrix(
        fault_ids=selected,
        full_suite=args.full_suite,
        reports_dir=args.reports_dir,
    )
    for res in summary.results:
        print(f"{res.fault_id}: {res.classification} (caught_by={list(res.caught_by)})")
    print(
        f"Summary: caught={summary.caught_count}/{summary.total_faults} "
        f"(detection_rate={summary.detection_rate:.2%}, "
        f"app_tree_unmodified={summary.app_tree_unmodified})"
    )
    return 0 if summary.caught_count == summary.total_faults and summary.app_tree_unmodified else 1


if __name__ == "__main__":
    raise SystemExit(main())
