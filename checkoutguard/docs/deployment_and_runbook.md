# CheckoutGuard Deployment & Operations Runbook

This runbook covers local verification, GitHub Actions CI release-readiness automation, and cloud deployment to **Render + Managed PostgreSQL** via the root [`render.yaml`](../../render.yaml) Blueprint.

> **Verification Scope Boundary**
> - **Verified Locally (Executed & Measured)**: Synchronous FastAPI + SQLAlchemy 2.0 application, Alembic migrations `0001`–`0003` (upgrade/downgrade), 170+ unit/API/SQL/Playwright UI/readiness tests on SQLite, `tools.deploy_start --preflight-only`, `FT-01`..`FT-08` zero-touch fault matrix (`caught=8/8`, `100.00%`), `readiness.engine`, and `reporting.dashboard`.
> - **Configured in GitHub Actions CI (`origin/main`)**: [`.github/workflows/checkoutguard-ci.yml`](../../.github/workflows/checkoutguard-ci.yml) and [`.github/workflows/checkoutguard-fault-matrix.yml`](../../.github/workflows/checkoutguard-fault-matrix.yml) are validated locally via contract/pipeline simulation tests; inspect the repository's GitHub Actions tab for hosted Ubuntu / Python 3.12 runs.
> - **Configured / Unexecuted Hosted Target (Render + PostgreSQL)**: [`render.yaml`](../../render.yaml) and `python -m tools.deploy_start` are configured and preflight-tested locally, **not yet executed against a live hosted Render instance**. Execute Section 3 below when provisioning the cloud service.

---

## 1. Environment Variables Reference

All application settings read environment variables prefixed with `CHECKOUTGUARD_` (no `.env` files or hardcoded secrets are committed to source control).

| Variable | Default | Production Requirement & Purpose |
|---|---|---|
| `CHECKOUTGUARD_ENVIRONMENT` | `development` | Set to `production` on Render. Enables `Secure` cookie attributes on `cg_session` (`HttpOnly`, `SameSite=Lax`, `Secure`) and `cg_csrf` (`HttpOnly=False`, `SameSite=Lax`, `Secure`). |
| `CHECKOUTGUARD_DATABASE_URL` | `sqlite:///./checkoutguard.db` | Primary SQLAlchemy 2.0 connection URL (`postgresql+psycopg://...`). |
| `DATABASE_URL` | *(unset)* | Render PostgreSQL `connectionString` (`postgres://...` or `postgresql://...`). Automatically normalized to `CHECKOUTGUARD_DATABASE_URL=postgresql+psycopg://...` by `python -m tools.deploy_start` without modifying `app/`. |
| `CHECKOUTGUARD_SEED_DEMO` | `false` (`deploy_start`) | Safe demo-fixture toggle (`true` / `false`). Defaults to `"false"` in `render.yaml` so production databases start empty unless explicitly enabled for a portfolio showcase. |
| `CHECKOUTGUARD_DEMO_PASSWORD` | *(generated)* | Configured with `generateValue: true` in `render.yaml`. When `CHECKOUTGUARD_SEED_DEMO=true` in `production`, `tools.deploy_start` **requires** a non-default secret of at least 12 characters and rejects the local development fallback. |
| `CHECKOUTGUARD_DEMO_TAX_RATE_BP` | `1800` | Illustrative demo tax rate in basis points (`1800` = `18.00%`). |
| `CHECKOUTGUARD_DEMO_SHIPPING_MINOR` | `9900` | Illustrative flat shipping fee in integer INR paise (`9900` = `₹99.00`). |
| `CHECKOUTGUARD_FREE_SHIPPING_THRESHOLD_MINOR` | `100000` | Discounted-subtotal threshold in integer INR paise for `₹0.00` shipping (`100000` = `₹1,000.00`). |
| `CHECKOUTGUARD_SESSION_IDLE_MINUTES` | `30` | Sliding idle session timeout in minutes. |
| `CHECKOUTGUARD_SESSION_ABSOLUTE_DAYS` | `7` | Hard session lifetime in days. |
| `CHECKOUTGUARD_MAX_FAILED_LOGIN_ATTEMPTS` | `5` | Consecutive failed login threshold triggering temporary lockout. |
| `CHECKOUTGUARD_LOCKOUT_MINUTES` | `15` | Account lockout duration in minutes. |
| `PORT` | `8000` | Injected automatically by Render for `uvicorn` bind port. |

---

## 2. Render + PostgreSQL Architecture (`render.yaml` & `tools.deploy_start`)

1. **Blueprint Manifest ([`render.yaml`](../../render.yaml))**:
   - **`checkoutguard-db`**: Managed Render PostgreSQL instance (`free` plan).
   - **`checkoutguard-web`**: Python 3.12 web service rooted at `rootDir: checkoutguard`.
     - **Build Command**: `pip install ".[postgres]"` (installs FastAPI, SQLAlchemy 2.0.x, Alembic, Argon2, Jinja2, Uvicorn, and `psycopg[binary]>=3.1`).
     - **Start Command**: `python -m tools.deploy_start`.
     - **Health Check Path**: `/api/v1/health`.
2. **Zero-Touch Startup Sequence (`python -m tools.deploy_start`)**:
   - Validates `CHECKOUTGUARD_ENVIRONMENT`, port bounds, and demo-seed secret guardrails.
   - Rewrites `postgres://` or `postgresql://` URLs to `postgresql+psycopg://`.
   - Runs `alembic upgrade head` (`0001_initial_schema` -> `0002_auth_session_lockout_csrf` -> `0003_order_shipping_address`) and verifies `SELECT 1`.
   - Runs idempotent `seed_demo_data` **only** when `CHECKOUTGUARD_SEED_DEMO=true` and `CHECKOUTGUARD_DEMO_PASSWORD` is a valid non-default secret (`>= 12` chars).
   - Starts `uvicorn app.main:create_app --factory --host 0.0.0.0 --port $PORT`.

### Safe Demo-Seed Controls
- Keep `CHECKOUTGUARD_SEED_DEMO=false` on shared or persistent environments.
- To enable fictional demo products, coupons (`DEMO10`, `FLAT500`), and demo accounts (`admin@checkoutguard.demo`, `customer@checkoutguard.demo`) for an interactive portfolio showcase:
  1. Confirm `CHECKOUTGUARD_DEMO_PASSWORD` is populated via Render's `generateValue: true` (inspect or rotate it in the Render Dashboard Environment tab—never commit it to Git).
  2. Set `CHECKOUTGUARD_SEED_DEMO=true` for one deploy (idempotent: safe across restarts), then optionally set it back to `false`.

---

## 3. Post-Deploy Hosted Verification Checklist (To Run on Live Render Deploy)

Run these checks after connecting the repository to Render Blueprints:

1. **Preflight & Migration Log Check**:
   - Confirm Render deploy logs show Alembic upgrading to `0003_order_shipping_address (head)` with zero errors before Uvicorn binds `$PORT`.
2. **Liveness / Database Readiness Endpoint**:
   ```bash
   curl -i https://<your-render-service>.onrender.com/api/v1/health
   ```
   - Expected when PostgreSQL is reachable: `HTTP/1.1 200 OK` with `{"status":"ok","database":"ok"}`.
   - Expected if PostgreSQL is paused/unreachable: `HTTP/1.1 503 Service Unavailable` with error code `DATABASE_UNAVAILABLE`.
3. **HTTPS Cookie & CSRF Hardening Check**:
   - Perform `POST /api/v1/auth/login` over HTTPS and confirm response `Set-Cookie` headers include:
     - `cg_session=...; HttpOnly; Path=/; SameSite=lax; Secure`
     - `cg_csrf=...; Path=/; SameSite=lax; Secure` (without `HttpOnly`, allowing `storefront.js` to send `X-CSRF-Token`).
4. **Expired Session & Idempotency Maintenance**:
   - Authenticated admins (with `X-CSRF-Token`) can purge expired sessions and settled expired idempotency keys via:
     `POST /api/v1/admin/maintenance/purge-expired`.

---

## 4. End-to-End QA Release-Readiness Handoff Runbook

Run the complete local release-readiness pipeline from `checkoutguard/`:

```powershell
# 1. Execute all SUT suites with JUnit XML <properties> export
pytest tests/unit --junitxml=reports/junit/unit.xml
pytest tests/api  --junitxml=reports/junit/api.xml
pytest tests/sql  --junitxml=reports/junit/sql.xml
pytest tests/ui   --junitxml=reports/junit/ui.xml

# 2. Execute isolated temp-overlay seeded fault matrix (opaque FT-01..FT-08)
python -m tools.fault_matrix --reports-dir reports/fault_matrix

# 3. (Local-only, optional) Join opaque summary with git-ignored .private/ answer key
python -m tools.join_answer_key --summary reports/fault_matrix/fault_matrix_summary.json

# 4. Evaluate 8-gate Release Readiness Engine (GO / GO_WITH_RISKS / NO_GO)
python -m readiness.engine `
  --junit-xml reports/junit/unit.xml `
  --junit-xml reports/junit/api.xml `
  --junit-xml reports/junit/sql.xml `
  --junit-xml reports/junit/ui.xml `
  --fault-summary reports/fault_matrix/fault_matrix_summary.json `
  --history-db reports/history/readiness_history.sqlite `
  --run-id release-candidate-1 `
  --require-fault-matrix `
  --json-out reports/readiness/readiness_report.json `
  --md-out reports/readiness/readiness_report.md `
  --html-out reports/dashboard/index.html

# 5. Or regenerate static HTML dashboard + companion JSON bundle standalone
python -m reporting.dashboard `
  --report-json reports/readiness/readiness_report.json `
  --history-db reports/history/readiness_history.sqlite `
  --html-out reports/dashboard/index.html `
  --data-json-out reports/dashboard/dashboard_data.json
```
