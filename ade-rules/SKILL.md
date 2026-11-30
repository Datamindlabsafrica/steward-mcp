---
name: steward-mcp
description: Use when tracking binding project decisions, technical debt, verified components, or session handoffs via Steward MCP.
---

# Steward MCP Operating Runbook

1. Call `steward_restore` at session start or after compaction to load `ANCHOR.md`.
2. Query slices with `steward_status` and `steward_query`—never ingest `active_state.json` directly.
3. Log settled choices via `steward_decide`; manage open constraints with `steward_debt_open` and `steward_debt_resolve`.
4. Use the two-tier commit flow (`steward_propose` -> `steward_adjudicate` -> `steward_promote`) for verified components.
5. Call `steward_freeze` before switching models or closing a milestone, and `steward_verify` to audit chain integrity.
