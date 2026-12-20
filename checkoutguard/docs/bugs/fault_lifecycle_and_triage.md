# Evidence-Based Defect & Seeded-Fault Triage Playbook

This document defines the bug-verification lifecycle enforced by CheckoutGuard's QA framework and seeded fault matrix (`FT-01`..`FT-08`).

> **Public Opaque-ID Rule**: Public documentation, code, CI logs, and reports reference seeded faults strictly by opaque ID (`FT-01`..`FT-08`). Local human-readable notes remain exclusively in git-ignored `.private/fault_answer_key.json`.

---

## 1. Four-State Fault Classification Contract

Every single-fault execution in `python -m tools.fault_matrix` is classified solely from unmutated baseline JUnit XML + fault-run JUnit XML:

| Classification | Meaning | Release-Readiness Impact (`G5_FAULT_MATRIX`) |
|---|---|---|
| `caught` | Every linked regression test ran and **passed** on the unmutated baseline, zero `<error>` outcomes occurred during the fault run, and at least one linked test failed (`<failure>`) with a message matching `expected_failure_substrings`. | **PASS** (when `caught_count == total_faults` and `app_tree_unmodified == True`). |
| `escaped` | Baseline passed and zero `<error>` outcomes occurred, but **zero** tests failed when the fault was active. | **FAIL (`NO_GO`)** — missing assertion or coverage gap. |
| `unrelated_failure` | One or more tests failed (or an `<error>` occurred), but none of the fault's linked regression tests failed with the expected failure signature. | **FAIL (`NO_GO`)** — brittle fixture, collection/setup error, or misattributed failure. |
| `unverified_baseline` | The unmutated baseline had a failure/error, or one of the fault's linked regression tests was `skipped` or missing on baseline. | **FAIL (`NO_GO`)** — a disabled fault is never proof of a fix unless its linked regression test passes on baseline. |

---

## 2. Standard Defect Triage & Fix-Verification Workflow

When investigating either a real regression (`G3_BLOCKER_CRITICAL_FAILURES` / `G4_NON_CRITICAL_BUDGET`) or an `escaped` / `unrelated_failure` fault ID:

1. **Inspect `ReadinessReport.failing_tests` & Gate Rationales**:
   - Open `readiness_report.md` (published in `$GITHUB_STEP_SUMMARY`) or `dashboard/index.html` (`Section 2: Failing & Errored Tests`) to identify the failing `nodeid`, `suite`, `severity`, `area`, and `flow`.
2. **Reproduce Deterministically**:
   - Re-run the exact `nodeid` locally with `pytest <nodeid> -vv` (all SUT fixtures use `FixedClock`, integer INR paise, and deterministic `FactorySequence` builders—no sleep timers or live external gateways).
   - For an opaque seeded fault `FT-XX`, run:
     ```powershell
     python -m tools.fault_matrix --fault FT-01 --reports-dir reports/triage
     ```
3. **Author or Tighten the Linked Regression Test**:
   - Tag every new test with `@pytest.mark.severity(...)`, `@pytest.mark.area(...)`, and `@pytest.mark.flow(...)`.
   - Assert the domain invariant directly (e.g., `on_hand == ledger_sum`, `coupons.used_count` parity, HTTP error code envelope, or HTML/SVG escaping) rather than superficial status-only checks.
4. **Prove Both Halves of the Evidence Contract**:
   - **Fault/Bug Present**: Linked test fails (`<failure>`, not `<error>`) for the expected assertion reason.
   - **Fix Applied / Baseline Clean**: Linked test executes (not `skipped`) and passes, `app_tree_unmodified` holds, and `python -m readiness.engine --require-fault-matrix` returns `GO`.
