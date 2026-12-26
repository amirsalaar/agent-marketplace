# Design Specification: <Task Title>

- **Run ID**: `<run-id>`
- **Ticket / Reference**: `<ticket-ref or N/A>`
- **Triage Size**: `S | M | L`
- **Base Branch**: `<base-branch>`

## 1. Problem & Goal
Concise statement of requirements, non-goals, and definition of done.

## 2. Acceptance Criteria
- [ ] AC-1: ...
- [ ] AC-2: ...

## 3. Architecture & Component Boundaries
Describe affected modules, data flow, and why this design fits existing repo conventions.

```mermaid
flowchart LR
    Client["Caller / Client"] --> API["Entrypoint / Handler"]
    API --> Service["Domain Service"]
    Service --> Store["Persistence / External API"]
```

## 4. Interfaces, Data Model & Compatibility
- **API / Type Contracts**: Exact signatures or payload schemas.
- **Schema / Migrations**: Expand-and-contract steps for zero-downtime rollout (or `None`).
- **Backwards Compatibility & Rollback**: Behavior of prior revisions during rollout/rollback.

## 5. Failure Modes & Security Boundaries
- Auth / RBAC / tenant isolation invariants
- Idempotency, retries, timeouts, and error handling
- Feature flag / rollout controls (if applicable)

## 6. Verification Strategy
- **Unit Tests**: Modules and negative cases
- **Integration / Local E2E**: Critical flows to verify locally
- **Live Post-Deploy Smoke Checks**: Non-destructive verification against deployed URL
