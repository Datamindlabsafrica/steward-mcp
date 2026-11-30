# Steward State Discipline (Antigravity / Generic AGENTS.md)

This repo uses **Steward MCP** (`steward-*` tools) as its single source of truth for decisions, technical debt, and verified components.

1. **Restore on start or after compaction:** Call `steward_restore` (or `steward_status`) before making architectural changes.
2. **Never dump `active_state.json`:** Always read slices via `steward_status` or `steward_query`.
3. **Record binding decisions:** When an architectural choice or tradeoff is settled, call `steward_decide` with the rationale.
4. **Never drop debt silently:** Log known bugs, shortcuts, or constraints with `steward_debt_open`; close them with proof via `steward_debt_resolve`.
5. **Respect the fail-closed gate:** Drafts go to `steward_propose`. Only call `steward_adjudicate` + `steward_promote` after running real verification/tests.
6. **Freeze before handoff:** Before ending a major cycle or switching models, call `steward_freeze` so `ANCHOR.md` stays current.
