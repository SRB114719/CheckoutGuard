# Portfolio Progress Tracker

_Last updated: 2026-12-10_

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
| M2 | Database design and e-commerce backend | **Next** |
| M3 | E-commerce storefront | Planned |
| M4 | Unit, API, integration and database testing | Planned |
| M5 | Playwright end-to-end testing | Planned |
| M6 | Fault injection | Planned |
| M7 | Release-readiness and risk engine | Planned |
| M8 | QA dashboard | Planned |
| M9 | CI and automated fault-matrix workflows | Planned |
| M10 | Documentation, final review and deployment | Planned |

## Tasks

### Completed
- [x] M1: Git repository initialized at the workspace root (branch `main`)
- [x] M1: Project skeleton under `checkoutguard/` with approved folder structure
- [x] M1: `pyproject.toml` with Ruff and pytest configuration (strict markers)
- [x] M1: GitHub Actions workflow at repo root, scoped to `checkoutguard/`
- [x] M1: Initial README, architecture doc, `.gitignore` (excludes `.private/`) and `.gitattributes` (LF endings)
- [x] M1: Foundation tests and first commit `41ca6b6`

### Ongoing
- None.

### Pending
- [ ] M2: Design proposal for the database and e-commerce backend, awaiting approval
- [ ] M2: Implementation, unit tests and code walkthrough
- [ ] Add a GitHub remote and run CI for the first time (needs your decision)
- [ ] Add the `.private/` answer key during M6 (local only)
- [ ] M3 to M10 as per the roadmap

## Test Results and Verification

Only results from real runs are recorded here. Nothing is claimed that has not been run.

| Date | Scope | Command | Result |
|---|---|---|---|
| 2026-12-10 | M1 lint | `ruff check .` | Passed (exit 0) |
| 2026-12-10 | M1 formatting | `ruff format --check .` | Passed, 3 files (exit 0) |
| 2026-12-10 | M1 tests | `pytest` | 3 passed (exit 0) |
| 2026-12-10 | M1 commit hygiene | `git diff --cached --check` | Clean (exit 0) |

**Not yet verified**
- The GitHub Actions workflow has not run (no remote). Locally it was only checked for valid YAML syntax.
- Local Python is 3.13 and CI is configured for 3.12.
- No application code exists yet, so there is no coverage, detection-rate or flakiness data.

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

## How to update this file
After each milestone: tick the tasks, move the **Next** marker, add verification rows with real command results and the commit hash, and record any new decisions.
