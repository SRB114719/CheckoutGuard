# CheckoutGuard Architecture

Status: planned design. Only the foundation (M1) is implemented.

```mermaid
flowchart LR
  subgraph SUT["Shop (system under test)"]
    UI --> API --> SVC["Services"] --> DB[("SQLite")]
    FLT["faults.py flags"] -.-> SVC
  end
  subgraph QA["Test suites"]
    T1["API"]; T2["SQL"]; T3["UI"]
  end
  QA --> SUT
  QA -->|"JUnit XML + evidence"| ING["Ingest"]
  ING --> H[("History DB")]
  H --> FL["Flaky detector"]
  H --> CMP["Run comparison"]
  H --> SC["Risk scorer + policy.yaml"]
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
  app/         shop: api, services, repositories, models, payments, templates, static, seed
  tests/       unit, api, sql, ui, factories
  readiness/   engine: ingest, store, scoring, flaky, decision, compare, bugs, config/policy.yaml
  reporting/   static dashboard generator and templates
  tools/       fault matrix (public, ID-only); answer key join (local only)
  tests_readiness/  unit tests for the engine and tools
  docs/        architecture, test strategy, ADRs, bugs, images
.private/      git-ignored answer key
```

Empty folders hold a `.gitkeep` placeholder that is removed when real files arrive.

## Milestones

| # | Milestone | Status |
|---|---|---|
| M1 | Git, skeleton, tooling, CI | Done |
| M2 | Domain core: catalog, cart, pricing | Planned |
| M3 | Coupons, inventory, checkout, payments, orders | Planned |
| M4 | HTTP API and server-rendered UI | Planned |
| M5 | Fault system and seeding | Planned |
| M6 | API, SQL and UI test suites | Planned |
| M7 | Engine: ingest, store, scoring, decision | Planned |
| M8 | Flaky detection, comparison, bug lifecycle | Planned |
| M9 | Dashboard | Planned |
| M10 | Fault matrix and CI workflows | Planned |
| M11 | README, docs, screenshots, interview guide | Planned |
