# Glossary

## Terms

- **Agent-first**: Development mode where AI agents can execute tasks autonomously under strict repo guardrails.
- **Execution plan**: Task contract in `docs/exec-plans/active/` used before non-trivial implementation.
- **Domain**: Business rules independent from transport, DB, or external APIs.
- **Application**: Use-case orchestration that coordinates domain logic and ports.
- **Infrastructure**: External adapters (DB/API/cache/SDK) implementing application ports.
- **Interface**: Input/output layer (HTTP handlers, templates, CLI) invoking use-cases.
- **Port**: Abstract contract declared in application layer for external dependencies.
- **Guardrail**: Mechanical check (lint/test/CI rule) preventing architectural or process drift.
- **Quality grade**: A-D score per area that tracks architectural health over time.
- **ADR**: Architecture Decision Record documenting context, choice, and consequences.
- **Human (UI actor)**: A person with a mouse who can click only what the UI renders (`templates/`, `static/`); anything not shown does not exist for them (owner's definition, 2026-12-24).
- **Agent (API actor)**: A client that sends JSON straight to HTTP routes and can use every field the backend accepts, including the ones the UI never shows.
- **UI boundary**: The human/agent line runs through the UI, not the backend: an option is agent-only by not being rendered in the UI, never by access checks in the route.
