"""In-process State Folding / Handoff Renderer (ANCHOR.md).

Folds the live typed ledger into a concise, human- and AI-readable Markdown handoff
document so any ADE session can recover binding decisions, open debt, verified
components, and current focus after compaction or a model swap.

Zero external dependencies (Python 3.10+ stdlib only).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List

from .engine import StewardEngine
from .gate import utc_now_iso


def render_anchor(engine: StewardEngine) -> str:
    """Render a clean Markdown handoff snapshot from live ledger state."""
    with engine.tier_lock():
        state = engine._load_state_locked()

    regs = state["registers"]
    focus = regs["§3"]["entries"][-1] if regs["§3"]["entries"] else {}
    decisions: List[Dict[str, Any]] = regs["§8"]["entries"]
    open_debt: List[Dict[str, Any]] = [d for d in regs["§7"]["entries"] if d.get("status") == "OPEN"]
    mechanisms: List[Dict[str, Any]] = regs["§2"]["entries"]
    open_proposals: List[Dict[str, Any]] = [p for p in state.get("proposals", []) if p.get("status") == "OPEN"]
    audit_count = len(state.get("audit_log", []))
    now = utc_now_iso()

    lines: List[str] = [
        f"# Steward Anchor — `{engine.project_id}`",
        "",
        f"> Generated `{now}` · Cycle `{state.get('active_cycle')}` · Audit entries: `{audit_count}`",
        "> **Do not hand-edit.** Regenerate with `steward_freeze` or `steward-mcp anchor`.",
        "",
        "## 1. Current Focus (§3)",
        f"- **Status:** {focus.get('status', 'INITIALIZED')}",
        f"- **Challenge:** {focus.get('presenting_challenge', 'None')}",
        f"- **Hypothesis:** {focus.get('hypothesis', 'N/A')}",
        f"- **Success Condition:** {focus.get('success_condition', 'N/A')}",
        f"- **Next Action:** {focus.get('next_action', 'Awaiting task')}",
        "",
        f"## 2. Binding Decisions (§8 — {len(decisions)} total)",
    ]

    if not decisions:
        lines.append("_No binding decisions recorded yet._")
    else:
        for dec in decisions[-15:]:
            if not isinstance(dec, dict):
                continue
            dec_id = dec.get("id") or dec.get("key", "?")
            dec_title = dec.get("title", "")
            dec_rationale = dec.get("rationale", "")
            raw_tags = dec.get("tags")
            tags = f" `[{', '.join(str(t) for t in raw_tags)}]`" if isinstance(raw_tags, list) and raw_tags else ""
            lines.append(f"- **{dec_id}** (`{dec.get('cycle', '')}`){tags}: **{dec_title}** — {dec_rationale}")

    lines.append("")
    lines.append(f"## 3. Open Debt & Constraints (§7 — {len(open_debt)} open)")
    if not open_debt:
        lines.append("_No open debt._")
    else:
        for debt in open_debt:
            if not isinstance(debt, dict):
                continue
            debt_id = debt.get("id") or debt.get("key", "?")
            blocker = f" *(Blocker: {debt.get('blocker')})*" if debt.get("blocker") else ""
            lines.append(f"- **`{debt_id}`**: {debt.get('description', '')}{blocker}")

    lines.append("")
    lines.append(f"## 4. Verified Components (§2 — {len(mechanisms)} canonical)")
    if not mechanisms:
        lines.append("_No gate-verified components promoted yet._")
    else:
        for m in mechanisms:
            if not isinstance(m, dict):
                continue
            m_id = m.get("id") or m.get("key", "?")
            pin = "pinned" if m.get("artifact_pinned") else "unpinned"
            lines.append(
                f"- **{m_id} — {m.get('name', '?')}** (`{m.get('promotion_basis', '')}`, `{pin}`, "
                f"`sha256:{str(m.get('source_hash', ''))[:12]}`): {m.get('description', '')}"
            )

    lines.append("")
    lines.append(f"## 5. Open Proposals (Tier-1 Drafts — NOT BINDING, {len(open_proposals)} open)")
    if not open_proposals:
        lines.append("_No unvalidated proposals._")
    else:
        for p in open_proposals[-10:]:
            if not isinstance(p, dict):
                continue
            p_id = p.get("id") or p.get("key", "?")
            lines.append(f"- `{p_id}` **{p.get('name', '?')}**: {p.get('description', '')} *(unverified draft)*")

    lines.append("")
    return "\n".join(lines)


def freeze_anchor(engine: StewardEngine) -> Dict[str, Any]:
    """Atomically write ANCHOR.md and record a FREEZE event in the audit chain."""
    markdown = render_anchor(engine)
    with engine.tier_lock():
        tmp = engine.project_dir / f".ANCHOR.{os.getpid()}.tmp"
        with open(tmp, "wb") as fh:
            fh.write(markdown.encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, engine.anchor_path)

        state = engine._load_state_locked()
        engine._append_audit(state, "FREEZE_ANCHOR", {"anchor_path": engine.anchor_path.name, "bytes": len(markdown)})
        engine._save_state_locked(state)

    return {
        "project_id": engine.project_id,
        "anchor_path": str(engine.anchor_path),
        "bytes": len(markdown),
        "markdown": markdown,
    }


def restore_anchor(engine: StewardEngine) -> Dict[str, Any]:
    """Return the folded ANCHOR.md handoff (rendered live if missing) plus compact status."""
    markdown = render_anchor(engine)
    return {
        "project_id": engine.project_id,
        "anchor_path": str(engine.anchor_path),
        "status": engine.status(),
        "markdown": markdown,
    }
