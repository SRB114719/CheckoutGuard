"""Local-only utility joining public opaque fault-matrix output with ``.private/`` answer key."""

import argparse
import json
from pathlib import Path
from typing import Any

from tools.fault_matrix import DEFAULT_REPORTS_DIR, PROJECT_ROOT

REPO_ROOT = PROJECT_ROOT.parent
DEFAULT_ANSWER_KEY_PATH = REPO_ROOT / ".private" / "fault_answer_key.json"


def join_summary_with_answer_key(
    summary_data: dict[str, Any],
    *,
    answer_key_path: Path = DEFAULT_ANSWER_KEY_PATH,
) -> dict[str, Any]:
    """Enrich an ID-only fault-matrix summary with local answer-key metadata if present."""
    answer_map: dict[str, dict[str, Any]] = {}
    answer_key_loaded = False
    if answer_key_path.is_file():
        raw = json.loads(answer_key_path.read_text(encoding="utf-8"))
        faults_section = raw.get("faults", raw)
        if isinstance(faults_section, dict):
            answer_map = faults_section
            answer_key_loaded = True

    enriched_results: list[dict[str, Any]] = []
    for entry in summary_data.get("results", []):
        fid = entry["fault_id"]
        merged = dict(entry)
        if fid in answer_map:
            merged["private_metadata"] = answer_map[fid]
        enriched_results.append(merged)

    output = dict(summary_data)
    output["answer_key_loaded"] = answer_key_loaded
    output["results"] = enriched_results
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Join fault_matrix_summary.json with local git-ignored .private answer key."
    )
    parser.add_argument(
        "--summary",
        type=Path,
        default=DEFAULT_REPORTS_DIR / "fault_matrix_summary.json",
    )
    parser.add_argument(
        "--answer-key",
        type=Path,
        default=DEFAULT_ANSWER_KEY_PATH,
    )
    args = parser.parse_args(argv)

    summary_data = json.loads(args.summary.read_text(encoding="utf-8"))
    joined = join_summary_with_answer_key(summary_data, answer_key_path=args.answer_key)
    print(json.dumps(joined, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
