# CheckoutGuard

An e-commerce checkout application **and** the QA framework that decides whether it is ready to release.

> **Status: M1–M4 complete; M5 (Playwright browser E2E suite) implemented.**
> Fault injection (M6) and Release Readiness Engine (M7–M9) are planned next.
> No coverage, flakiness, or fault-detection figures are claimed until measured by real runs.

## What it includes / will include

1. **Shop**: a synchronous FastAPI + SQLAlchemy 2.0 checkout application (auth/sessions/CSRF, catalogue, cart, integer minor-unit INR pricing, coupons, append-only inventory ledger, SQL-backed mock payment gateway, two-transaction idempotent checkout, cancellation, refunds, and reconciliation), with storefront UI and seeded faults in upcoming milestones.
2. **Test suites**: pytest unit, API, SQL validation, and headless Chromium Playwright UI tests, tagged by `severity`, `area`, and `flow` with JUnit XML `<properties>` export.
3. **Release Readiness Engine**: ingests results, scores risk with an explainable YAML policy, detects flaky tests, compares runs over time, and produces an evidence-backed GO / GO WITH RISKS / NO-GO decision.
4. **Dashboard**: a static HTML report.
5. **Fault matrix**: runs the suite once per seeded fault to measure test effectiveness. All payment data and credentials are fictional.

See [docs/architecture.md](docs/architecture.md) for the design and milestone plan.

## Local setup & verification

Requires Python 3.11+.

```powershell
cd checkoutguard
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
python -m playwright install chromium

# Apply migrations, seed demo fixtures, and start the API server
alembic upgrade head
python -m app.seed
uvicorn app.main:create_app --factory --reload

# Lint, format check, and run the test suite
ruff check .
ruff format --check .
pytest
```

## Repository layout

See [docs/architecture.md](docs/architecture.md#folder-structure).
