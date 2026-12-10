# CheckoutGuard

An e-commerce checkout application **and** the QA framework that decides whether it is ready to release.

> **Status: M1 (foundation) only.** There is no application or test suite yet.
> No results, coverage or detection-rate figures are claimed until they are measured by real runs.

## What it will be

1. **Shop**: a FastAPI checkout app (catalog, cart, pricing, coupons, inventory, payments, orders) with intentionally seeded faults.
2. **Test suites**: pytest API tests, SQL validation tests and Playwright UI tests, tagged by severity and area.
3. **Release Readiness Engine**: ingests results, scores risk with an explainable YAML policy, detects flaky tests, compares runs over time and produces an evidence-backed GO / GO WITH RISKS / NO-GO decision.
4. **Dashboard**: a static HTML report.
5. **Fault matrix**: runs the suite once per seeded fault to measure test effectiveness. All payment data and credentials are fictional.

See [docs/architecture.md](docs/architecture.md) for the design and the milestone plan.

## Setup (current M1 checks)

Requires Python 3.11+.

```powershell
cd checkoutguard
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

ruff check .
ruff format --check .
pytest
```

## Repository layout

See [docs/architecture.md](docs/architecture.md#folder-structure).
