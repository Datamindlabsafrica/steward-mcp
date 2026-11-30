# Steward State Discipline (Claude Code — CLAUDE.md)

Use the `steward` MCP server to preserve decisions, technical debt, and verified components across compactions and model switches:

- At session start or after `/compact`, call `steward_restore` to load binding decisions and open debt.
- Do not read `.steward/*/active_state.json` directly; use `steward_status` and `steward_query`.
- Log architectural decisions with `steward_decide` and track open constraints with `steward_debt_open` / `steward_debt_resolve`.
- Draft unverified ideas with `steward_propose`; promote verified components through `steward_adjudicate` -> `steward_promote`.
- Call `steward_freeze` before ending a work cycle so `.steward/<project>/ANCHOR.md` is up to date.
