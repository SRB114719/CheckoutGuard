"""M10 tests for Render/PostgreSQL preflight, demo-seed secret guardrails, and repo hygiene."""

import json
import secrets
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.seed.demo_data import DEFAULT_DEMO_PASSWORD
from tools.deploy_start import (
    DeployConfigError,
    normalize_database_url,
    resolve_deploy_config,
)
from tools.deploy_start import main as deploy_start_main
from tools.fault_matrix import compute_app_tree_digest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PROJECT_ROOT.parent

_EXCLUDED_DIR_NAMES = frozenset(
    {
        ".git",
        ".private",
        ".venv",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
        "checkoutguard.egg-info",
        "reports",
    }
)
_TEXT_SUFFIXES = frozenset(
    {".py", ".md", ".toml", ".yml", ".yaml", ".ini", ".html", ".j2", ".js", ".css"}
)


def _iter_public_repo_text_files() -> list[Path]:
    files: list[Path] = []
    for candidate in sorted(REPO_ROOT.rglob("*")):
        if any(part in _EXCLUDED_DIR_NAMES for part in candidate.relative_to(REPO_ROOT).parts):
            continue
        if not candidate.is_file():
            continue
        if candidate.name in {".gitignore", ".gitattributes"} or candidate.suffix in _TEXT_SUFFIXES:
            files.append(candidate)
    return files


def test_normalize_database_url_and_production_seed_guardrails() -> None:
    assert (
        normalize_database_url("postgres://u:p@db.internal:5432/cg")
        == "postgresql+psycopg://u:p@db.internal:5432/cg"
    )
    assert (
        normalize_database_url("postgresql://u:p@db.internal:5432/cg")
        == "postgresql+psycopg://u:p@db.internal:5432/cg"
    )
    assert (
        normalize_database_url("postgresql+psycopg://u:p@db.internal:5432/cg")
        == "postgresql+psycopg://u:p@db.internal:5432/cg"
    )
    assert normalize_database_url("sqlite:///./demo.db") == "sqlite:///./demo.db"

    with pytest.raises(DeployConfigError, match="must not be empty"):
        normalize_database_url("   ")

    with pytest.raises(DeployConfigError, match="Missing database URL"):
        resolve_deploy_config({"CHECKOUTGUARD_ENVIRONMENT": "production"})

    # Production demo seeding MUST reject missing, short, or local fallback demo passwords
    for bad_pw in ("", "short123", DEFAULT_DEMO_PASSWORD):
        env_map = {
            "CHECKOUTGUARD_ENVIRONMENT": "production",
            "DATABASE_URL": "postgres://u:p@host:5432/cg",
            "CHECKOUTGUARD_SEED_DEMO": "true",
        }
        if bad_pw:
            env_map["CHECKOUTGUARD_DEMO_PASSWORD"] = bad_pw
        with pytest.raises(DeployConfigError):
            resolve_deploy_config(env_map)

    generated_secret = secrets.token_urlsafe(24)
    cfg = resolve_deploy_config(
        {
            "CHECKOUTGUARD_ENVIRONMENT": "production",
            "DATABASE_URL": "postgres://u:p@host:5432/cg",
            "CHECKOUTGUARD_SEED_DEMO": "true",
            "CHECKOUTGUARD_DEMO_PASSWORD": generated_secret,
            "PORT": "10000",
        }
    )
    assert cfg.database_url == "postgresql+psycopg://u:p@host:5432/cg"
    assert cfg.port == 10000
    assert cfg.seed_demo is True
    assert cfg.demo_password == generated_secret


def test_deploy_start_preflight_migrations_health_and_production_secure_cookies(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{(tmp_path / 'preflight.db').as_posix()}"
    generated_pw = secrets.token_urlsafe(24)

    rc = deploy_start_main(
        ["--preflight-only"],
        env={
            "CHECKOUTGUARD_ENVIRONMENT": "production",
            "DATABASE_URL": db_url,
            "CHECKOUTGUARD_SEED_DEMO": "true",
            "CHECKOUTGUARD_DEMO_PASSWORD": generated_pw,
        },
    )
    assert rc == 0

    prod_settings = Settings(environment="production", database_url=db_url)
    application = create_app(prod_settings)
    try:
        with TestClient(application, base_url="https://checkoutguard.onrender.example") as client:
            health = client.get("/api/v1/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok", "database": "ok"}

            login = client.post(
                "/api/v1/auth/login",
                json={"email": "customer@checkoutguard.demo", "password": generated_pw},
            )
            assert login.status_code == 200
            set_cookie_headers = login.headers.get_list("set-cookie")
            assert len(set_cookie_headers) >= 2
            assert all("Secure" in header for header in set_cookie_headers)
    finally:
        application.state.engine.dispose()


def test_render_blueprint_docs_boundaries_and_repo_opaque_hygiene() -> None:
    digest = compute_app_tree_digest()
    assert len(digest) == 64

    render_manifest = REPO_ROOT / "render.yaml"
    assert render_manifest.is_file()
    render_text = render_manifest.read_text(encoding="utf-8")
    assert "\t" not in render_text
    assert "rootDir: checkoutguard" in render_text
    assert 'buildCommand: pip install ".[postgres]"' in render_text
    assert "startCommand: python -m tools.deploy_start" in render_text
    assert "healthCheckPath: /api/v1/health" in render_text
    assert "key: CHECKOUTGUARD_DEMO_PASSWORD\n        generateValue: true" in render_text
    assert 'key: CHECKOUTGUARD_SEED_DEMO\n        value: "false"' in render_text
    assert DEFAULT_DEMO_PASSWORD not in render_text

    pyproject_data = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    opt_deps = pyproject_data["project"]["optional-dependencies"]
    assert "postgres" in opt_deps
    assert any(dep.startswith("psycopg[binary]") for dep in opt_deps["postgres"])

    # Guardrail 2: Docs clearly separate local verification from unexecuted live Render checks
    runbook_text = (PROJECT_ROOT / "docs" / "deployment_and_runbook.md").read_text(encoding="utf-8")
    cg_readme_text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    assert "not yet executed against a live hosted Render instance" in runbook_text
    assert "not yet executed against a live hosted Render instance" in cg_readme_text
    assert DEFAULT_DEMO_PASSWORD not in runbook_text
    assert DEFAULT_DEMO_PASSWORD not in cg_readme_text

    # Confirm .gitignore excludes .private/ and reports/
    gitignore_text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".private/" in gitignore_text

    # If local .private/fault_answer_key.json is present, ensure zero private strings leaked
    answer_key_path = REPO_ROOT / ".private" / "fault_answer_key.json"
    forbidden_private_strings: list[str] = []
    if answer_key_path.is_file():
        raw_key = json.loads(answer_key_path.read_text(encoding="utf-8"))
        for entry in raw_key.get("faults", {}).values():
            for field_name in ("title", "root_cause", "business_impact"):
                val = entry.get(field_name, "")
                if isinstance(val, str) and len(val) >= 16:
                    forbidden_private_strings.append(val)

    public_files = _iter_public_repo_text_files()
    assert public_files
    for pub_file in public_files:
        content = pub_file.read_text(encoding="utf-8")
        for secret_phrase in forbidden_private_strings:
            assert secret_phrase not in content, (
                f"Private answer-key text leaked into {pub_file.relative_to(REPO_ROOT).as_posix()}"
            )
