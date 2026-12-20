# CheckoutGuard Test Strategy

This document defines the multi-layer test architecture, risk-metadata taxonomy, JUnit XML ingestion contract, and financial/inventory invariants used to evaluate release readiness.

## 1. Test Layers (`checkoutguard/tests/`)

| Suite (`suite` property) | Directory | Primary Scope |
|---|---|---|
| `unit` | `tests/unit/` | Pure logic, `Decimal` / `ROUND_HALF_UP` integer-paise arithmetic, pricing & coupon boundary matrices, `FixedClock`, Jinja2 INR formatting, open-redirect & autoescape helpers, Argon2id / token primitives |
| `api` | `tests/api/` | FastAPI HTTP & HTML contracts (`TestClient`), dynamic route security/RBAC/CSRF matrix, idempotent two-transaction checkout/cancel/refund/reconcile flows, storefront `data-testid` & XSS contracts |
| `sql` | `tests/sql/` | Alembic `0001`–`0003` upgrade/downgrade round-trips, `CHECK` & partial unique index enforcement, two-transaction isolation across gateway calls, deterministic two-session contention, 18-table global SQL invariants |
| `ui` | `tests/ui/` | Real browser Playwright E2E flows driving `data-testid` selectors against live storefront + `/api/v1` (added in M5) |

Deterministic builders live under `tests/factories/` (`FactorySequence`, `make_user`, `make_category`, `make_product_with_stock`, `make_coupon`, `make_address_payload`, `login_as`) — using monotonic sequences, integer INR paise, and `FixedClock` with zero randomness or OS-thread sleep flakiness.

## 2. Mandatory Risk Taxonomy (`severity`, `area`, `flow`)

Every test under `tests/` is required by `tests/conftest.py` (`pytest_collection_modifyitems`) and `--strict-markers` in `pyproject.toml` to carry all three markers:

- **`@pytest.mark.severity(level)`**: `blocker` | `critical` | `major` | `minor`
- **`@pytest.mark.area(name)`**: `system` | `security` | `auth` | `catalogue` | `inventory` | `cart` | `coupons` | `pricing` | `payment` | `orders` | `storefront`
- **`@pytest.mark.flow(name)`**: `foundation` | `browse` | `auth` | `cart` | `checkout` | `cancel` | `refund` | `reconcile` | `admin`

Collection fails immediately (`pytest.UsageError`) if any SUT test omits a marker or uses an unapproved value.

## 3. JUnit XML Contract for the Release Readiness Engine (M7)

During collection, `tests/conftest.py` exports `suite`, `severity`, `area`, and `flow` into `item.user_properties`. Running:

```powershell
pytest --junitxml=artifacts/junit.xml
```

emits `<properties>` inside every `<testcase>` element:

```xml
<testcase classname="..." name="...">
  <properties>
    <property name="suite" value="api"/>
    <property name="severity" value="blocker"/>
    <property name="area" value="security"/>
    <property name="flow" value="auth"/>
  </properties>
</testcase>
```

M7's `readiness/ingest` module reads these properties directly to weight failures by `severity`, group risk by `area`/`flow`, and verify seeded-fault detection in M6/M9.

## 3b. Zero-Touch Isolated Fault Matrix (`checkoutguard/tools/`)

- Production `checkoutguard/app/` remains unmodified on `main`.
- `python -m tools.fault_matrix` copies `app/` into an isolated temporary overlay directory per opaque fault ID (`FT-01`..`FT-08`), installs a highest-priority `sys.meta_path[0]` finder via `sitecustomize.py`, runs `pytest --junitxml=...`, and removes the temp directory.
- A fault is classified as **`caught`** only when:
  1. All linked regression tests executed and **`passed`** on the unmutated baseline run, and
  2. At least one linked test had an actual **`failed`** (`<failure>`) outcome (never `skipped` or `error`) matching `expected_failure_substrings`, with zero pytest collection/setup `<error>` outcomes.
- Human-readable fault descriptions live exclusively in git-ignored `.private/fault_answer_key.json` and can be joined locally via `python -m tools.join_answer_key`.

## 3c. Release Readiness & Risk Engine (`checkoutguard/readiness/` & `reporting/`)

- `python -m readiness.engine` ingests one or more JUnit XML files (`unit`, `api`, `sql`, `ui`), validates `<properties>` against `readiness/config/policy.toml`, ingests optional M6 `fault_matrix_summary.json` (stripping any non-public / `.private/` fields so reports stay strictly opaque `FT-01`..`FT-08`), persists run history in SQLite (`readiness/store.py` with deterministic `replace` / `error` duplicate `run_id` policies), separates `flaky_demo` tests from genuine rolling-window flakiness (`readiness/flaky.py`), compares against the previous run (`readiness/compare.py`), scores risk (`0.00`–`100.00`), and evaluates 8 policy gates (`G1`–`G8`) to emit **`GO`**, **`GO_WITH_RISKS`**, or **`NO_GO`** alongside deterministic JSON, Markdown, and optional static HTML (`--html-out`) artifacts.
- `python -m reporting.dashboard` aggregates `readiness_report.json` and SQLite run history (`reporting/trends.py`) into a self-contained, HTML/SVG-autoescaped static HTML QA dashboard (`reporting/templates/dashboard.html.j2`) and companion `dashboard_data.json` bundle (strictly opaque `FT-01`..`FT-08` IDs, `flaky_demo` excluded from rolling genuine pass rates).
- `.github/workflows/checkoutguard-ci.yml` executes the 4-job staged pipeline (`lint-and-backend-suites`, `playwright-ui-suite`, `fault-matrix` across `FT-01`..`FT-08`, and `release-readiness-gate` with `$GITHUB_REPOSITORY`-scoped `main` SQLite history carry-forward, `if: always()` JSON/Markdown/HTML dashboard artifact publication, and strict non-zero gate enforcement), while `.github/workflows/checkoutguard-fault-matrix.yml` runs scheduled and `workflow_dispatch` deep `--full-suite` fault-matrix audits without `.private/` or any modification to `checkoutguard/app/`.
- `python -m tools.deploy_start` (paired with root `render.yaml`) normalizes Render `postgres://` / `postgresql://` URLs to `postgresql+psycopg://`, enforces non-default generated `CHECKOUTGUARD_DEMO_PASSWORD` checks when `CHECKOUTGUARD_SEED_DEMO=true` in `production`, applies `alembic upgrade head`, and verifies `SELECT 1` before starting Uvicorn (leaving `checkoutguard/app/` untouched; live hosted Render execution is tracked separately from local/CI verification).

## 4. Core SQL & Domain Invariants Verified

1. **Money & Totals**: All monetary columns are integer INR paise (`Decimal` + `ROUND_HALF_UP`, floats rejected), and every order satisfies `total_minor = subtotal_minor - discount_minor + tax_minor + shipping_minor`.
2. **Append-Only Stock Ledger**: For every product, `0 <= inventory.reserved <= inventory.on_hand` and `inventory.on_hand == SUM(stock_movements.quantity_delta WHERE reason IN ('restock', 'adjustment', 'sale', 'return'))`; partial unique index `uq_stock_movements_return_order_product` blocks duplicate return restocks.
3. **Two-Transaction Payment & Refund Safety**: No DB transaction spans `PaymentGateway` calls; `uq_payments_succeeded_order` guarantees at most one succeeded payment per order; `payment.status == 'voided'` is reserved for cancelled `pending_payment` orders while `paid -> refunded` preserves `payment.status == 'succeeded'` and restores stock only after a confirmed gateway refund (`attempt_number` `1..3`).
4. **Coupon Accounting**: `coupons.used_count == COUNT(coupon_redemptions WHERE status IN ('reserved', 'consumed'))`.
5. **Dynamic Security & Storefront Contracts**: Every unsafe `/api/v1/*` route outside the explicit login/register allowlist enforces session authentication + session-bound `X-CSRF-Token`; every `/api/v1/admin/*` route enforces `require_admin`; storefront templates autoescape HTML, validate `?next=` paths, avoid `innerHTML`, and preserve stable `data-testid` hooks for Playwright.
