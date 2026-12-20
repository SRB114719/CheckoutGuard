"""JUnit XML ``<properties>`` and opaque fault-matrix JSON ingestion.

Design guardrails:
- Missing, empty, or malformed XML never crashes the decision engine: all structural
  defects are captured in ``IngestionDiagnostics`` so the engine always produces a
  deterministic ``NO_GO`` report and exit code ``1``.
- Fault-matrix ingestion explicitly extracts ONLY public opaque fields (``FT-01``..``FT-08``)
  and drops any unknown or ``.private/`` answer-key fields if present in an input file.
"""

import json
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from readiness.models import (
    FaultMatrixEvidence,
    IngestedSuiteBundle,
    IngestedTestCase,
    IngestionDiagnostics,
    OpaqueFaultEntry,
    TestOutcome,
)
from readiness.policy import ReadinessPolicy

_TRUTHY_PROP_VALUES = frozenset({"1", "true", "yes"})
_MAX_FAILURE_MESSAGE_CHARS = 400


def _reconstruct_nodeid(classname: str, name: str, file_attr: str = "") -> str:
    if not classname:
        if file_attr:
            normalized_file = file_attr.replace("\\", "/")
            return f"{normalized_file}::{name}"
        return name
    parts = classname.split(".")
    mod_idx = next(
        (idx for idx, seg in enumerate(parts) if seg.startswith("test_")),
        len(parts) - 1,
    )
    file_rel = "/".join(parts[: mod_idx + 1]) + ".py"
    class_segments = parts[mod_idx + 1 :]
    return "::".join([file_rel, *class_segments, name])


def _truncate_message(raw: str) -> str:
    cleaned = " ".join(raw.strip().split())
    if len(cleaned) <= _MAX_FAILURE_MESSAGE_CHARS:
        return cleaned
    return cleaned[: _MAX_FAILURE_MESSAGE_CHARS - 3] + "..."


def _parse_duration(raw_time: str | None) -> float:
    if not raw_time:
        return 0.0
    try:
        parsed = float(raw_time)
    except ValueError:
        return 0.0
    return parsed if parsed >= 0.0 else 0.0


def ingest_junit_xml_files(
    xml_paths: Sequence[Path],
    *,
    policy: ReadinessPolicy,
) -> IngestedSuiteBundle:
    """Parse one or more JUnit XML files and validate ``suite``/``severity``/``area``/``flow``."""
    xml_file_labels = tuple(p.as_posix() for p in xml_paths)
    xml_errors: list[str] = []
    cases: list[IngestedTestCase] = []
    seen_nodeids: set[str] = set()
    duplicate_nodeids: list[str] = []
    metadata_violations: list[str] = []
    total_suite_errors = 0

    if not xml_paths:
        xml_errors.append("No JUnit XML input paths were provided.")
        return IngestedSuiteBundle(
            cases=(),
            diagnostics=IngestionDiagnostics(
                xml_files=(),
                xml_errors=tuple(xml_errors),
            ),
        )

    allowed_suites = set(policy.taxonomy.allowed_suites)
    allowed_severities = set(policy.taxonomy.allowed_severities)
    allowed_areas = set(policy.taxonomy.allowed_areas)
    allowed_flows = set(policy.taxonomy.allowed_flows)

    for xml_path in xml_paths:
        label = xml_path.as_posix()
        if not xml_path.is_file():
            xml_errors.append(f"Missing JUnit XML file: {label}")
            continue
        try:
            raw_content = xml_path.read_text(encoding="utf-8")
        except OSError as exc:
            xml_errors.append(f"Unreadable JUnit XML file {label}: {exc}")
            continue
        if not raw_content.strip():
            xml_errors.append(f"Empty JUnit XML file: {label}")
            continue
        try:
            root = ET.fromstring(raw_content)
        except ET.ParseError as exc:
            xml_errors.append(f"Malformed JUnit XML in {label}: {exc}")
            continue

        if root.tag == "testsuite":
            suites = [root]
        elif root.tag == "testsuites":
            suites = list(root.findall("testsuite"))
        else:
            xml_errors.append(
                f"Invalid root XML element '<{root.tag}>' in {label} "
                "(expected <testsuite> or <testsuites>)."
            )
            continue

        if not suites:
            xml_errors.append(f"No <testsuite> elements found in {label}.")
            continue

        file_case_count = 0
        for suite_el in suites:
            try:
                suite_err = int(suite_el.attrib.get("errors", "0"))
            except ValueError:
                suite_err = 1
                xml_errors.append(f"Invalid non-integer errors attribute in {label}.")
            total_suite_errors += max(suite_err, 0)

            for tc_el in suite_el.findall("testcase"):
                file_case_count += 1
                nodeid = _reconstruct_nodeid(
                    tc_el.attrib.get("classname", ""),
                    tc_el.attrib.get("name", "unnamed_test"),
                    tc_el.attrib.get("file", ""),
                )
                if nodeid in seen_nodeids and nodeid not in duplicate_nodeids:
                    duplicate_nodeids.append(nodeid)
                seen_nodeids.add(nodeid)

                props = {
                    prop.attrib["name"]: prop.attrib.get("value", "")
                    for prop in tc_el.findall("./properties/property")
                    if "name" in prop.attrib
                }

                suite_val = props.get("suite") or None
                severity_val = props.get("severity") or None
                area_val = props.get("area") or None
                flow_val = props.get("flow") or None
                flaky_demo = props.get("flaky_demo", "").strip().lower() in _TRUTHY_PROP_VALUES

                reasons: list[str] = []
                if suite_val is None or suite_val not in allowed_suites:
                    reasons.append(f"suite={suite_val!r}")
                if severity_val is None or severity_val not in allowed_severities:
                    reasons.append(f"severity={severity_val!r}")
                if area_val is None or area_val not in allowed_areas:
                    reasons.append(f"area={area_val!r}")
                if flow_val is None or flow_val not in allowed_flows:
                    reasons.append(f"flow={flow_val!r}")
                if reasons:
                    metadata_violations.append(f"{nodeid} ({', '.join(reasons)})")

                err_el = tc_el.find("error")
                fail_el = tc_el.find("failure")
                skip_el = tc_el.find("skipped")

                if err_el is not None:
                    outcome: TestOutcome = "error"
                    msg = f"{err_el.attrib.get('message', '')} {err_el.text or ''}"
                    failure_message = _truncate_message(msg)
                elif fail_el is not None:
                    outcome = "failed"
                    msg = f"{fail_el.attrib.get('message', '')} {fail_el.text or ''}"
                    failure_message = _truncate_message(msg)
                elif skip_el is not None:
                    outcome = "skipped"
                    failure_message = _truncate_message(skip_el.attrib.get("message", ""))
                else:
                    outcome = "passed"
                    failure_message = ""

                cases.append(
                    IngestedTestCase(
                        nodeid=nodeid,
                        outcome=outcome,
                        duration_seconds=_parse_duration(tc_el.attrib.get("time")),
                        suite=suite_val,
                        severity=severity_val,
                        area=area_val,
                        flow=flow_val,
                        flaky_demo=flaky_demo,
                        failure_message=failure_message,
                        source_xml=label,
                    )
                )

        if file_case_count == 0 and total_suite_errors == 0:
            xml_errors.append(f"JUnit XML file contains zero <testcase> entries: {label}")

    return IngestedSuiteBundle(
        cases=tuple(cases),
        diagnostics=IngestionDiagnostics(
            xml_files=xml_file_labels,
            xml_errors=tuple(xml_errors),
            suite_error_count=total_suite_errors,
            duplicate_nodeids=tuple(duplicate_nodeids),
            metadata_violations=tuple(metadata_violations),
        ),
    )


def ingest_fault_matrix_summary(
    summary_path: Path,
) -> tuple[FaultMatrixEvidence | None, tuple[str, ...]]:
    """Parse M6 fault-matrix JSON, stripping any non-public / ``.private/`` fields."""
    label = summary_path.as_posix()
    if not summary_path.is_file():
        return None, (f"Missing fault-matrix summary file: {label}",)
    try:
        raw_text = summary_path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, (f"Unreadable fault-matrix summary file {label}: {exc}",)
    if not raw_text.strip():
        return None, (f"Empty fault-matrix summary file: {label}",)
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return None, (f"Malformed fault-matrix JSON in {label}: {exc}",)

    if not isinstance(payload, dict):
        return None, (f"Fault-matrix JSON root must be an object in {label}.",)

    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        return None, (f"Fault-matrix JSON missing 'results' list in {label}.",)

    try:
        sanitized_entries: list[OpaqueFaultEntry] = []
        for item in raw_results:
            if not isinstance(item, dict):
                return None, (f"Fault-matrix result entry must be an object in {label}.",)
            # Explicitly copy ONLY public opaque keys so .private/ metadata can never leak.
            sanitized_entries.append(
                OpaqueFaultEntry(
                    fault_id=item["fault_id"],
                    classification=item["classification"],
                    baseline_verified=item["baseline_verified"],
                    caught_by=tuple(item.get("caught_by", ())),
                    failed_tests=tuple(item.get("failed_tests", ())),
                    errored_tests=tuple(item.get("errored_tests", ())),
                    skipped_linked_tests=tuple(item.get("skipped_linked_tests", ())),
                )
            )

        evidence = FaultMatrixEvidence(
            source_path=label,
            total_faults=payload["total_faults"],
            caught_count=payload["caught_count"],
            escaped_count=payload["escaped_count"],
            unrelated_failure_count=payload["unrelated_failure_count"],
            unverified_baseline_count=payload["unverified_baseline_count"],
            detection_rate=payload["detection_rate"],
            app_tree_unmodified=payload["app_tree_unmodified"],
            results=tuple(sanitized_entries),
        )
    except (KeyError, TypeError, ValidationError) as exc:
        return None, (f"Invalid fault-matrix summary schema in {label}: {exc}",)

    return evidence, ()
