# CheckoutGuard

An e-commerce checkout application **and** the evidence-based QA release-readiness platform that decides whether it is safe to ship (`GO` / `GO_WITH_RISKS` / `NO_GO`).

> **Verification Scope**
> - **Verified Locally (Executed & Measured)**: M1–M10 implemented and verified on Windows / Python 3.13 + SQLite — full `unit`, `api`, `sql`, headless Chromium Playwright `ui`, and `tests_readiness` suites passing, `FT-01`..`FT-08` isolated temp-overlay fault matrix (`caught=8/8`, `100.00%`, `app_tree_unmodified=True`), 8-gate Release Readiness Engine, static HTML QA dashboard, and `tools.deploy_start --preflight-only`.
> - **Configured in GitHub Actions CI**: [`.github/workflows/checkoutguard-ci.yml`](../.github/workflows/checkoutguard-ci.yml) and [`.github/workflows/checkoutguard-fault-matrix.yml`](../.github/workflows/checkoutguard-fault-matrix.yml) (Ubuntu / Python 3.12; verified locally via contract & pipeline simulation tests).
> - **Configured / Unexecuted Hosted Target**: [`render.yaml`](../render.yaml) (Render Web Service + Managed PostgreSQL) is configured and preflight-tested locally, not yet executed against a live hosted Render instance.

---

## What It Includes

1. **Shop (`app/`)**: Synchronous FastAPI + SQLAlchemy 2.0 (`>=2.0,<2.1`) + server-rendered Jinja2 storefront (`autoescape=True`, stable `data-testid` hooks, `textContent`-only DOM updates):
   - Argon2id authentication, opaque hashed session tokens, `HttpOnly`/`SameSite=Lax`/`Secure` (in `production`) cookies, 30m idle / 7d absolute timeouts, 5-attempt / 15m lockout, and session-bound `X-CSRF-Token` enforcement.
   - Product catalogue, categories, live inventory (`on_hand - reserved`), append-only `stock_movements` ledger, shopping cart (`1..99` live-priced items), and `Clock`-driven coupons (`percent_bp`, `fixed_minor`, per-user & global limits).
   - Integer minor-unit INR paise pricing (`Decimal` + `ROUND_HALF_UP`, floats rejected), SQL-backed `MockPaymentGateway` (`voided` cancellation tombstones, cumulative refund cap), and **two-transaction** idempotent checkout, cancellation, full-order refunds (`attempt_number` `1..3`), and pending/unknown reconciliation.
2. **Multi-Layer Test Suites (`tests/`)**: `unit`, `api`, `sql`, and headless Chromium Playwright `ui` suites, with mandatory `@pytest.mark.severity`, `@pytest.mark.area`, and `@pytest.mark.flow` taxonomy exported to JUnit XML `<properties>`.
3. **Zero-Touch Seeded Fault Matrix (`tools/`)**: Injects one opaque fault (`FT-01`..`FT-08`) per run into an isolated temporary overlay (`sys.meta_path[0]`) without modifying `app/`. Public code and CI artifacts remain strictly opaque; local human descriptions live exclusively in git-ignored `.private/fault_answer_key.json`.
4. **Release Readiness Engine (`readiness/`)**: Ingests per-suite JUnit XML + opaque fault-matrix evidence, stores multi-run history in SQLite, isolates `flaky_demo` showcases from genuine rolling-window flakiness, compares runs over time, scores risk (`0`–`100`) via [`readiness/config/policy.toml`](readiness/config/policy.toml), and evaluates 8 policy gates (`G1`–`G8`) to output `GO`, `GO_WITH_RISKS`, or `NO_GO`.
5. **Static HTML QA Dashboard (`reporting/`)**: Generates a self-contained, HTML/SVG-autoescaped static HTML dashboard (`dashboard.html.j2`, inline SVG score & fault-detection trend charts, opaque fault heatmap) paired with `dashboard_data.json`.
6. **CI & Cloud Deployment**: Staged GitHub Actions workflows and a zero-`app/`-touch Render + PostgreSQL Blueprint ([`render.yaml`](../render.yaml) + `python -m tools.deploy_start`).

---

## Quickstart (Local Development & Verification)

Requires Python 3.11+.

```powershell
cd checkoutguard
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
python -m playwright install chromium

# Apply Alembic migrations, seed fictional demo data, and launch storefront + /api/v1
alembic upgrade head
python -m app.seed
uvicorn app.main:create_app --factory --reload

# Lint, format check, and execute all SUT + readiness suites
ruff check .
ruff format --check .
pytest
```

### Run the Fault Matrix, Readiness Engine & Static QA Dashboard

```powershell
# 1. Generate per-suite JUnit XML with <properties>
pytest tests/unit --junitxml=reports/junit/unit.xml
pytest tests/api  --junitxml=reports/junit/api.xml
pytest tests/sql  --junitxml=reports/junit/sql.xml
pytest tests/ui   --junitxml=reports/junit/ui.xml

# 2. Run isolated temp-overlay fault matrix (FT-01..FT-08; app/ remains untouched)
python -m tools.fault_matrix --reports-dir reports/fault_matrix

# 3. Evaluate 8-gate Release Readiness verdict + emit JSON, Markdown & HTML dashboard
python -m readiness.engine `
  --junit-xml reports/junit/unit.xml `
  --junit-xml reports/junit/api.xml `
  --junit-xml reports/junit/sql.xml `
  --junit-xml reports/junit/ui.xml `
  --fault-summary reports/fault_matrix/fault_matrix_summary.json `
  --history-db reports/history/readiness_history.sqlite `
  --run-id local-rc1 `
  --require-fault-matrix `
  --json-out reports/readiness/readiness_report.json `
  --md-out reports/readiness/readiness_report.md `
  --html-out reports/dashboard/index.html
```

---

## Documentation

- [Architecture & Milestone Overview](docs/architecture.md)
- [Multi-Layer Test Strategy & Invariants](docs/test_strategy.md)
- [Deployment (Render + PostgreSQL) & Operations Runbook](docs/deployment_and_runbook.md)
- [ADR-0001: Core Architecture & Readiness Decisions](docs/decisions/0001-core-architecture-and-readiness-adrs.md)
- [Evidence-Based Defect & Seeded-Fault Triage Playbook](docs/bugs/fault_lifecycle_and_triage.md)
