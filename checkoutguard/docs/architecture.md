# CheckoutGuard Architecture

Status: M1–M10 are implemented and verified locally (foundation, backend, Jinja2 storefront, unit/API/SQL suites, Playwright E2E UI tests, zero-touch fault-matrix tooling, Release Readiness Engine, Static HTML QA Dashboard, GitHub Actions CI workflows, and Render + PostgreSQL deployment configuration & runbooks). Live cloud execution on Render is user-triggered (see [deployment_and_runbook.md](deployment_and_runbook.md)).

```mermaid
flowchart LR
  subgraph SUT["Shop (system under test)"]
    UI --> API --> SVC["Services"] --> DB[("SQLite")]
    FLT["Temp-overlay fault matrix (FT-01..FT-08)"] -.-> SVC
  end
  subgraph QA["Test suites"]
    T1["API"]; T2["SQL"]; T3["UI"]
  end
  QA --> SUT
  QA -->|"JUnit XML + evidence"| ING["Ingest"]
  ING --> H[("History DB")]
  H --> FL["Flaky detector"]
  H --> CMP["Run comparison"]
  H --> SC["Risk scorer + policy.toml"]
  FL --> DEC["Decision engine"]
  SC --> DEC
  DEC --> DASH["Static HTML dashboard"]
  CMP --> DASH
  MX["Fault matrix"] -->|"caught / escaped by ID"| H
```

## Key decisions

- One Git repo at the workspace root; workflows in root `.github/workflows/`, scoped to `checkoutguard/`.
- SQLite and server-rendered pages keep the stack manageable for one developer.
- Seeded faults are opaque IDs in public code. Descriptions live in git-ignored `.private/`.
- A fault counts as **caught** only when its expected test fails for the expected reason. Unrelated failures do not count.
- A fault being disabled is not proof of a fix: its linked regression test must pass with the fault off.
- One fault per fault-matrix run, with deterministic fixtures.
- Flaky-test demonstrations are kept separate from genuine reliability statistics.
- CI history is carried between runs as workflow artifacts initially.
- All credentials and payment data are fictional. Core checkout takes priority over auth.

## Folder structure

```
checkoutguard/
  app/         shop: api, core, models, payments, schemas, seed, services, static, templates, web
  tests/       unit, api, sql, ui, factories
  readiness/   engine: ingest, store, scoring, flaky, compare, decision, engine, config/policy.toml
  reporting/   JSON/Markdown readiness exporters, multi-run trend/SVG builder, static HTML dashboard generator & templates
  tools/       fault matrix (public, ID-only); deploy_start (Render/Postgres preflight); answer key join (local only)
  tests_readiness/  unit & contract tests for engine, dashboard, CI workflows, and deployment hygiene
  docs/        architecture, test strategy, deployment runbook, ADRs, fault triage, images
render.yaml    Render Web Service + Managed PostgreSQL Blueprint
.private/      git-ignored answer key
```

Empty folders hold a `.gitkeep` placeholder that is removed when real files arrive.

## Milestones

| # | Milestone | Status |
|---|---|---|
| M1 | Project foundation and Git setup | Done |
| M2 | Database design and e-commerce backend | Done |
| M3 | E-commerce storefront | Done |
| M4 | Unit, API, integration and database testing | Done |
| M5 | Playwright end-to-end testing | Done |
| M6 | Fault injection | Done |
| M7 | Release-readiness and risk engine | Done |
| M8 | QA dashboard | Done |
| M9 | CI and automated fault-matrix workflows | Done |
| M10 | Documentation, final review and deployment | Done (local verification complete; hosted Render deploy user-triggered) |
