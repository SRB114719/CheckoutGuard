# ADR-0001: Core Architecture & Release-Readiness Engine Decisions

- **Status**: Accepted (M1–M10)
- **Scope**: `checkoutguard/` (System Under Test, Seeded Fault Matrix, Release Readiness Engine, Static QA Dashboard, CI & Deployment)

---

## 1. Synchronous FastAPI + SQLAlchemy 2.0 Without Repository Indirection
- **Context**: A single-developer e-commerce SUT + QA platform needs clear transactional boundaries that behave identically on local SQLite and hosted PostgreSQL.
- **Decision**: Use synchronous FastAPI endpoints, synchronous SQLAlchemy `>=2.0,<2.1` sessions (`autoflush=False`, `expire_on_commit=False`), explicit `UTCDateTime`, and `VARCHAR` + `CHECK` constraints with SQLite/PostgreSQL-compatible partial unique indexes—calling SQLAlchemy sessions directly in `app/services/` without an extra repository layer.
- **Consequences**: Eliminates async greenlet pitfalls on SQLite, keeps two-transaction payment boundaries explicit and auditable, and simplifies deterministic contention testing across two independent SQLAlchemy sessions.

## 2. Integer Minor-Unit INR Paise & `Decimal` (`ROUND_HALF_UP`)
- **Context**: Binary floating-point money introduces rounding drift across discounts, basis-point taxes, and cumulative refund caps.
- **Decision**: Store all monetary fields as integer INR paise (`*_minor`), reject `float` inputs at runtime, and compute percentage discounts/taxes exclusively via `Decimal` with `ROUND_HALF_UP`.
- **Consequences**: Exact arithmetic parity across Python, SQLite, PostgreSQL, Jinja2 `₹X,XXX.XX` rendering, and order-total `CHECK` constraints (`total_minor = subtotal_minor - discount_minor + tax_minor + shipping_minor`).

## 3. Two-Transaction Gateway Isolation & Tombstone Cancellation
- **Context**: Holding an open database transaction across an external payment/refund RPC locks rows and risks orphan charges on network timeouts.
- **Decision**: Split `checkout`, `cancel_order`, `refund_order`, and `reconcile_order` into **Tx 1** (validate, reserve stock/coupon, persist pending order/payment/refund + `IdempotencyKey`, commit), **External Gateway Call** (deterministic `gateway_ref`, no DB session held open), and **Tx 2** (conditional status `UPDATE` checking `rowcount == 1` before applying `commit_sale`, `release_stock`, `restore_return`, or coupon transitions). Pending cancelled charges write a `voided` tombstone so late gateway confirmations cannot settle a cancelled order.
- **Consequences**: Zero DB locks held across gateway I/O, idempotent retry safety on `504` timeouts and `402` declines, and strict protection against double-release or double-restock.

## 4. Zero-Touch Temp-Overlay Fault Injection & Private Answer-Key Separation
- **Context**: Feature-flagging bugs inside production `app/` code risks shipping dead/dangerous branches or revealing an assessment answer key in public commits.
- **Decision**: Keep `checkoutguard/app/` 100% clean on `main`. `tools/fault_matrix.py` copies `app/` into an isolated temporary directory per run, applies one opaque `FaultSpec` (`FT-01`..`FT-08`), prepends `_OverlayAppFinder` at `sys.meta_path[0]` via `sitecustomize.py`, and verifies `compute_app_tree_digest()` is unchanged afterward. Human descriptions live solely in git-ignored `.private/fault_answer_key.json`.
- **Consequences**: Production code stays untouched, CI verifies `8/8` fault detection safely without `.private/`, and `readiness/ingest.py` + `reporting/` enforce `extra="forbid"` and `^FT-\d{2,}$` so private descriptions can never leak into published artifacts.

## 5. Evidence-Based Fault Classification & `flaky_demo` Isolation
- **Context**: Counting any suite crash as "caught" or mixing intentional flaky-test demonstrations into historical pass rates distorts QA metrics.
- **Decision**:
  1. A seeded fault counts as **`caught`** only when all linked regression tests executed and **passed** on the unmutated baseline run (`skipped`/missing -> `unverified_baseline`) AND at least one linked test had an actual `<failure>` outcome (never `skipped` or `<error>`) matching `expected_failure_substrings` with zero `<error>` outcomes.
  2. Tests carrying `<property name="flaky_demo" value="true"/>` are tracked separately under `demo_flaky_tests` and excluded from `genuine_flaky_tests` and `rolling_genuine_pass_rate_pct`.
- **Consequences**: Detection rates and stability gates reflect genuine regression-catching signal rather than fixture errors or demo noise.

## 6. Stdlib TOML Policy + Static HTML & Companion JSON Dashboard
- **Context**: Release-readiness policies and visual dashboards must be easy to audit locally, attach to GitHub Actions artifacts, and host statically without extra servers or CDN dependencies.
- **Decision**: Store declarative policy thresholds and weights in `readiness/config/policy.toml` (parsed via Python 3.11+ stdlib `tomllib` + Pydantic v2), persist multi-run history in SQLite (`readiness/store.py`), and generate a self-contained HTML/SVG-autoescaped dashboard (`dashboard.html.j2`) paired with `dashboard_data.json`.
- **Consequences**: Zero external YAML/charting library dependencies, offline-capable visual trend artifacts even on `NO_GO` CI runs, and deterministic `--timestamp-utc` reproducibility.
