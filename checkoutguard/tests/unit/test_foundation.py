"""Foundation checks: guard repo-level guarantees the whole design depends on."""

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
PROJECT_ROOT = REPO_ROOT / "checkoutguard"

pytestmark = [
    pytest.mark.severity("minor"),
    pytest.mark.area("system"),
    pytest.mark.flow("foundation"),
]


def test_private_answer_key_is_git_ignored():
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".private/" in gitignore


def test_workflows_live_at_repo_root_only():
    assert (REPO_ROOT / ".github" / "workflows" / "checkoutguard-ci.yml").is_file()
    assert not (PROJECT_ROOT / ".github").exists()


def test_approved_top_level_folders_exist():
    for name in ("app", "tests", "readiness", "reporting", "tools", "docs"):
        assert (PROJECT_ROOT / name).is_dir(), name
