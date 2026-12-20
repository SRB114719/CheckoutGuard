# Portfolio Progress Tracker

_Last updated: 2026-12-20_

## Project: CheckoutGuard (Quality Analyst track)

An e-commerce checkout application plus the QA framework that decides whether it is ready to release.
It combines API, SQL and UI test suites with a Release Readiness Engine that scores risk, detects flaky tests,
tracks history and produces an evidence-backed GO / GO WITH RISKS / NO-GO decision.
Seeded faults measure whether the tests actually catch bugs.

**Data Engineer track:** not started.

## Roadmap

| # | Milestone | Status |
|---|---|---|
| M1 | Project foundation and Git setup | Done (commit `41ca6b6`) |
| M2 | Database design and e-commerce backend | Done (M2.1 `6b2e8a5` .. M2.11 `0b4aaba`) |
| M3 | E-commerce storefront | Done (commit `66916d0`) |
| M4 | Unit, API, integration and database testing | Done (commit `26ff6f2`) |
| M5 | Playwright end-to-end testing | Done (commit `39e0f21`) |
| M6 | Fault injection | Done (commit `4d495f9`) |
| M7 | Release-readiness and risk engine | Done (commit `bd4c6c2`) |
| M8 | QA dashboard | Done (commit `9d05daf`) |
| M9 | CI and automated fault-matrix workflows | Done (commit `dad9d8b`) |
| M10 | Documentation, final review and deployment | Done (locally verified; hosted Render deploy user-triggered) |

## Tasks

### Completed
- [x] M1: Git repository initialized at the workspace root (branch `main`)
- [x] M1: Project skeleton under `checkoutguard/` with approved folder structure
- [x] M1: `pyproject.toml` with Ruff and pytest configuration (strict markers)
- [x] M1: GitHub Actions workflow at repo root, scoped to `checkoutguard/`
- [x] M1: Initial README, architecture doc, `.gitignore` (excludes `.private/`) and `.gitattributes` (LF endings)
- [x] M1: Foundation tests and first commit `41ca6b6`
- [x] M2 design approved (v3): schema, checkout/refund flows, idempotency, inventory ledger, auth and admin RBAC
- [x] M2.1: Dependencies installed in `.venv` (fastapi, uvicorn, sqlalchemy 2.0.x, pydantic-settings, httpx for tests)
- [x] M2.1: `app/core`: settings (INR, illustrative 18% demo tax rate), synchronous SQLAlchemy engine/session (SQLite foreign keys enabled), `UTCDateTime` column type, Decimal/minor-unit money helpers, injectable clocks, stable JSON error model
- [x] M2.1: Application factory `create_app()` and `GET /api/v1/health` (HTTP 503 with code `DATABASE_UNAVAILABLE` when the database is unreachable)
- [x] M2.1: Removed obsolete `app/repositories/` and `app/api/` placeholders
- [x] M2.1: 71 new unit and API tests (74 total)
- [x] M2.1: Committed at `6b2e8a5`
- [x] M2.2: 18 SQLAlchemy 2.x ORM models, constraints, partial unique indexes, Alembic `0001_initial_schema.py`, and 7 SQL/migration tests (81 total) — committed at `f3684bc`
- [x] M2.3: Argon2id auth, opaque hashed sessions, HttpOnly/SameSite=Lax cookies, 30m idle / 7d absolute timeouts, 5-attempt/15m lockout, CSRF protection, Alembic `0002_auth_session_lockout_csrf.py`, and 9 unit/API tests (90 total) — committed at `f91e8ac`
- [x] M2.4: Public catalogue/categories API, `POST /api/v1/admin/products` (RBAC + CSRF), idempotent demo seed with restock ledger, and 4 API/SQL tests (94 total) — committed at `a59d2aa`
- [x] M2.5: Inventory service with atomic conditional SQL updates, append-only stock ledger, `POST /api/v1/admin/inventory/{id}/adjust` (RBAC + CSRF), and 3 SQL/API tests (97 total) — committed at `0e64c15`
- [x] M2.6: Shopping cart API (authenticated users only, live pricing, `1..99` bounds, CSRF), coupon validation/redemption service (`percent_bp`, `fixed_minor`, `Clock`, atomic `used_count`, conditional `consume`/`release`), and 4 API/SQL tests (101 total) — committed at `1c50977`
- [x] M2.7: Integer minor-unit pricing service (`Decimal`/`ROUND_HALF_UP`, shipping threshold) and SQL-backed `MockPaymentGateway` (idempotent `gateway_ref`, conflict checks, `voided` tombstone, cumulative refund cap), and 5 unit/SQL tests (106 total) — committed at `c5fa11a`
- [x] M2.8: Orders API (`GET /api/v1/orders`, `GET /api/v1/orders/{id}`), shipping address migration `0003_order_shipping_address.py`, and two-transaction idempotent checkout (`POST /api/v1/checkout`, `Idempotency-Key`, zero-total fast path, timeout retry safety), and 6 API/SQL tests (112 total) — committed at `ff59194`
- [x] M2.9: Two-transaction order cancellation (`POST /api/v1/orders/{id}/cancel`, `voided` charge tombstone), full-order admin refunds (`POST /api/v1/admin/orders/{id}/refund`, `attempt_number` `1..3`, `restore_return`), and pending/unknown payment & refund reconciliation (`POST /api/v1/admin/orders/{id}/reconcile`), and 5 API/SQL tests (117 total) — committed at `a8da383`
- [x] M2.10: Admin management API (categories, product PATCH with `model_fields_set`, coupons CRUD with UTC validation, order filtering, stock ledger endpoint), seeded demo coupons (`DEMO10`, `FLAT500`), and 2 new API tests + seed test update (119 total) — committed at `17a220a`
- [x] M2.11: Backend hardening (`POST /api/v1/admin/maintenance/purge-expired` with UTC-aware cutoffs and unsettled-idempotency guardrail, HTTP error code mapping, `alembic.ini` `path_separator = os`, obsolete `.gitkeep` cleanup), full-lifecycle `/api/v1` E2E + invariant suite (121 total tests), and M2 closeout docs (`README.md`, `docs/architecture.md`, `PROGRESS.md`) — committed at `0b4aaba`
- [x] Connected GitHub remote `origin` (`https://github.com/SRB114719/CheckoutGuard.git`) and pushed M2 commits to `main`
- [x] M3: Server-rendered Jinja2 storefront (`app/web/`, 10 templates with stable `data-testid` attributes, `styles.css`, `storefront.js` with `textContent`-only DOM updates, CSRF header forwarding, `Idempotency-Key` on checkout & cancel, safe `?next=` validation, `Decimal`-based `₹X,XXX.XX` formatting), and 5 unit/API tests (126 total) — committed at `66916d0`
- [x] M4: Risk-metadata taxonomy (`severity` / `area` / `flow`) across all suites with JUnit XML `<properties>` export, deterministic test factories (`tests/factories/`), pricing/coupon boundary suite, dynamic FastAPI security/RBAC/CSRF route matrix, storefront `data-testid`/INR/XSS contract suite, deterministic two-session contention & 18-table SQL invariant audit, and `docs/test_strategy.md` (152 total tests) — committed at `26ff6f2`
- [x] M5: Headless Chromium Playwright E2E UI test suite (`tests/ui/`, in-process Uvicorn `live_server` with `FixedClock` & `MockPaymentGateway`, `pageerror` + `console.error` guards, 6 E2E tests covering browse/filter/search, auth/open-redirect, cart/coupon preview, happy-path checkout, 402 `Idempotency-Key` rotation retry, 504 timeout recovery, cancel, admin refund/ledger, and cross-user isolation; 158 total tests) and CI Chromium install step — committed at `39e0f21`
- [x] M6: Zero-touch isolated temp-overlay fault matrix (`tools/`), opaque `FT-01`..`FT-08` catalog (`caught=8/8`, `100.00%`, `app_tree_unmodified=True`), local git-ignored `.private/fault_answer_key.json` + joiner, and 4 readiness tests (162 total tests) — committed at `4d495f9`
- [x] M7: Release Readiness & Risk Engine (`readiness/` & `reporting/`: `policy.toml`, single/multi-suite JUnit XML `<properties>` + opaque fault-matrix ingestion, SQLite run-history store with `replace`/`error` duplicate `run_id` policies, `flaky_demo`-isolated rolling flaky detector, run-over-run comparison, 8-gate `GO` / `GO_WITH_RISKS` / `NO_GO` evaluator, `python -m readiness.engine` CLI, deterministic JSON/Markdown exporters, and 8 new readiness tests — 170 total tests) — committed at `bd4c6c2`
- [x] M8: Static HTML QA dashboard & trend aggregator (`reporting/trends.py`, `reporting/dashboard.py`, `dashboard.html.j2` with HTML/SVG `autoescape=True` and inline SVG charts, `ReadinessReport.failing_tests` + Markdown diagnostic table, `python -m reporting.dashboard` CLI, `--html-out` on `readiness.engine`, and 3 new dashboard/trend tests — 173 total tests) — committed at `9d05daf`
- [x] M9: GitHub Actions CI & automated fault-matrix workflows (`.github/workflows/checkoutguard-ci.yml` 4-job staged pipeline with `$GITHUB_REPOSITORY`-scoped SQLite history carry-forward, `if: always()` JSON/Markdown/HTML dashboard artifact publication & strict non-zero gate enforcement; `.github/workflows/checkoutguard-fault-matrix.yml` scheduled/dispatch deep audit; and 2 CI contract/simulation tests — 175 total tests) — committed at `dad9d8b`
- [x] M10: Render + PostgreSQL deployment manifest (`render.yaml` with `CHECKOUTGUARD_SEED_DEMO=false` & `generateValue: true` on `CHECKOUTGUARD_DEMO_PASSWORD`), `pyproject.toml` `postgres` extra, zero-`app/`-touch `tools/deploy_start.py` migrator/starter, `docs/deployment_and_runbook.md`, ADR-0001, opaque fault-triage playbook, root & project `README.md` closeout, and 3 deployment/hygiene tests (178 total tests)

### Ongoing
- None (CheckoutGuard M1–M10 locally complete; awaiting final commit & optional user-triggered hosted Render deploy)

### Pending
- [ ] Optional live cloud deployment on Render + Managed PostgreSQL using `render.yaml` (see `checkoutguard/docs/deployment_and_runbook.md`)

## Test Results and Verification

Only results from real runs are recorded here. Nothing is claimed that has not been run.

| Date | Scope | Command | Result |
|---|---|---|---|
| 2026-12-10 | M1 lint | `ruff check .` | Passed (exit 0) |
| 2026-12-10 | M1 formatting | `ruff format --check .` | Passed, 3 files (exit 0) |
| 2026-12-10 | M1 tests | `pytest` | 3 passed (exit 0) |
| 2026-12-10 | M1 commit hygiene | `git diff --cached --check` | Clean (exit 0) |
| 2026-12-15 | M2.1 lint | `ruff check .` | Passed (exit 0) |
| 2026-12-15 | M2.1 formatting | `ruff format --check .` | Passed, 22 files (exit 0) |
| 2026-12-15 | M2.1 tests | `pytest` | 74 passed, 1 warning (exit 0) |
| 2026-12-15 | M2.1 whitespace | `git diff --check` | Clean (exit 0); untracked new files scanned separately, no issues |
| 2026-12-15 | M2.1 dependency pin | `sqlalchemy.__version__` | 2.0.59 (constraint `>=2.0,<2.1`) |
| 2026-12-18 | M2.11 lint | `ruff check .` | Passed (exit 0) |
| 2026-12-18 | M2.11 formatting | `ruff format --check .` | Passed, 83 files (exit 0) |
| 2026-12-18 | M2.11 tests | `pytest` | 121 passed, 1 warning (exit 0) |
| 2026-12-18 | M3 lint | `ruff check .` | Passed (exit 0) |
| 2026-12-18 | M3 formatting | `ruff format --check .` | Passed, 88 files (exit 0) |
| 2026-12-18 | M3 tests | `pytest` | 126 passed, 1 warning (exit 0) |
| 2026-12-19 | M4 lint | `ruff check .` | Passed (exit 0) |
| 2026-12-19 | M4 formatting | `ruff format --check .` | Passed, 96 files (exit 0) |
| 2026-12-19 | M4 tests + JUnit XML | `pytest --junitxml=...` | 152 passed, 1 warning; 152/152 `<testcase>` `<properties>` verified (exit 0) |
| 2026-12-19 | M5 lint | `ruff check .` | Passed (exit 0) |
| 2026-12-19 | M5 formatting | `ruff format --check .` | Passed, 101 files (exit 0) |
| 2026-12-19 | M5 tests (incl. Playwright UI) | `pytest` | 158 passed, 1 warning (exit 0) |
| 2026-12-19 | M6 fault matrix | `python -m tools.fault_matrix` | `caught=8/8` (`100.00%`, `app_tree_unmodified=True`, exit 0) |
| 2026-12-19 | M6 lint | `ruff check .` | Passed (exit 0) |
| 2026-12-19 | M6 formatting | `ruff format --check .` | Passed, 107 files (exit 0) |
| 2026-12-19 | M6 tests (incl. UI & readiness) | `pytest` | 162 passed, 1 warning (exit 0) |
| 2026-12-20 | M7 lint | `ruff check .` | Passed (exit 0) |
| 2026-12-20 | M7 formatting | `ruff format --check .` | Passed, 122 files (exit 0) |
| 2026-12-20 | M7 tests (incl. UI & readiness) | `pytest` | 170 passed, 1 warning (exit 0) |
| 2026-12-20 | M8 lint | `ruff check .` | Passed (exit 0) |
| 2026-12-20 | M8 formatting | `ruff format --check .` | Passed, 125 files (exit 0) |
| 2026-12-20 | M8 tests (incl. UI & readiness) | `pytest` | 173 passed, 1 warning (exit 0) |
| 2026-12-20 | M9 lint | `ruff check .` | Passed (exit 0) |
| 2026-12-20 | M9 formatting | `ruff format --check .` | Passed, 126 files (exit 0) |
| 2026-12-20 | M9 tests (incl. UI & readiness) | `pytest` | 175 passed, 1 warning (exit 0) |
| 2026-12-20 | M10 lint (local) | `ruff check .` | Passed (exit 0) |
| 2026-12-20 | M10 formatting (local) | `ruff format --check .` | Passed, 131 files (exit 0) |
| 2026-12-20 | M10 tests (local: unit, API, SQL, Playwright UI, readiness & deploy hygiene) | `pytest` | 178 passed, 1 warning (exit 0) |

**Configured vs Hosted / Unexecuted Checks**
- **GitHub Actions CI (`origin/main`)**: Configured for Ubuntu / Python 3.12 (`.github/workflows/checkoutguard-ci.yml` & `checkoutguard-fault-matrix.yml`) and validated locally via contract/pipeline simulation tests; check the repository's GitHub Actions tab for hosted runner status after pushing.
- **Render + Managed PostgreSQL (`render.yaml`)**: Blueprint and `python -m tools.deploy_start` (`--preflight-only`) are verified locally on SQLite (PostgreSQL-compatible types, constraints, and partial unique indexes), **not yet executed against a live hosted Render PostgreSQL instance**.
- **Baseline Warning**: `pytest` reports 1 expected warning (down from 41 after adding `path_separator = os` in `alembic.ini`): Starlette's `TestClient` deprecates using `httpx` in favour of `httpx2`.

## Important Technical Decisions

| Decision | Reason |
|---|---|
| Single Git repo at the workspace root; workflows in root `.github/workflows/`, scoped to `checkoutguard/` | Holds both career tracks and lets GitHub find the workflows |
| Python, pytest, Playwright, FastAPI, SQLite | One language, no external services, easy to run in CI |
| Static HTML dashboard, data kept in JSON | Simple to publish, and a live UI can be added later |
| Seeded faults are opaque IDs in public code; descriptions live in git-ignored `.private/` | Keeps the answer key private while allowing CI-safe verification |
| A fault counts as caught only when its expected test fails for the expected reason | Unrelated failures must not inflate the detection rate |
| A disabled fault is not proof of a fix; its linked regression test must pass with the fault off | Evidence-based bug lifecycle |
| One fault per matrix run with deterministic fixtures | Isolated, repeatable results |
| Flaky-test demonstrations kept separate from genuine reliability statistics | Avoids misleading numbers |
| CI history carried between runs as workflow artifacts | Simplest option to start; revisit if artifacts expire too soon |
| All credentials and payment data are fictional; core checkout takes priority over authentication | Safety and scope control |
| `.gitattributes` forces LF line endings | Avoids CRLF differences between Windows and CI |
| Money stored as integer minor units (paise), Decimal for calculations, ROUND_HALF_UP, floats rejected | Same behaviour on SQLite and PostgreSQL; avoids float rounding errors |
| Currency INR with an illustrative, configurable 18% demo tax rate | A demo setting, not a claim about real GST rules |
| SQLAlchemy pinned to `>=2.0,<2.1` | 2.1 resolved by default; staying on the reviewed 2.0 line |
| Synchronous endpoints and SQLAlchemy sessions | Simpler, suits SQLite |
| No repositories layer; services use the session directly | Less indirection for a single developer |
| `orders` is the single source of idempotency; refunds restore stock only after a confirmed gateway refund | Prevents duplicate orders, charges and refunds (M2 design v3) |

## How to update this file
After each milestone: tick the tasks, update the milestone status in the roadmap (Planned, **In progress**, Done), add verification rows with real command results and the commit hash, and record any new decisions.
