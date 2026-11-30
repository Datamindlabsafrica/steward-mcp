"""Clean-room Steward State Engine (v5.4 / public release).

Maintains a local, hash-chained, typed-register ledger (`active_state.json`) per project:
  §1  SYSTEM SUBSTRATE    — durable project facts and identity
  §2  MECHANISM STACK     — verified, gate-promoted components (M-numbers)
  §3  ACTIVE FOCUS        — single-slot presenting challenge / hypothesis / next action
  §4  RETIRED APPROACHES  — superseded mechanisms and deprecated use-names
  §5  RISK REGISTER       — tracked risks and mitigations
  §6  MODULE LEDGER       — architectural modules and epistemic notes
  §7  CARRIED DEBT        — open technical debt and constraints (no silent deletion)
  §8  DECISION LOG        — cycle-anchored binding decisions (DEC-NNNN)
  §9  CONVENTIONS         — project-wide locked conventions
  §10 INTENT AUDIT        — reserved for machine-generated intent gate verdicts (v1.1+)

Plus Tier-1 `proposals` (cheap unvalidated drafts separated from canonical §2).

Zero external dependencies (Python 3.10+ stdlib only).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

from .gate import (
    CapabilityGate,
    GateRefused,
    canonical_bytes,
    sha256_bytes,
    utc_now_iso,
)


class IntegrityError(Exception):
    """Raised when a mutability, schema, or referential integrity invariant is violated."""


class GateRequired(IntegrityError):
    """Raised when a canonical §2 write arrives without a valid, unspent gate token."""


class LedgerWriteError(OSError):
    """Raised when atomic state persistence fails (fail-closed)."""


REGISTER_TITLES: Dict[str, str] = {
    "§1": "SYSTEM SUBSTRATE",
    "§2": "MECHANISM STACK",
    "§3": "ACTIVE FOCUS",
    "§4": "RETIRED APPROACHES",
    "§5": "RISK REGISTER",
    "§6": "MODULE LEDGER",
    "§7": "CARRIED DEBT",
    "§8": "DECISION LOG",
    "§9": "CONVENTIONS",
    "§10": "INTENT AUDIT",
}

REGISTER_ALIASES: Dict[str, str] = {
    "substrate": "§1",
    "identity": "§1",
    "mechanisms": "§2",
    "verified": "§2",
    "components": "§2",
    "focus": "§3",
    "triad": "§3",
    "retired": "§4",
    "deprecated": "§4",
    "risks": "§5",
    "modules": "§6",
    "debt": "§7",
    "liabilities": "§7",
    "decisions": "§8",
    "commitments": "§8",
    "conventions": "§9",
    "intent_audit": "§10",
    "audit": "§10",
}

VALID_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# Process-local reentrant lock state: lock_path -> (RLock, depth, file_handle)
_PROC_LOCK_GUARD = threading.Lock()
_PROC_LOCKS: Dict[str, Dict[str, Any]] = {}


def validate_project_id(project_id: str) -> str:
    """Refuse path traversal, separators, leading dots, or malformed project IDs."""
    if not isinstance(project_id, str) or not project_id.strip():
        raise IntegrityError("project_id must be a non-empty string.")
    cleaned = project_id.strip()
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned or cleaned.startswith("."):
        raise IntegrityError(f"Unsafe project_id refused: {project_id!r}")
    if not VALID_PROJECT_ID_RE.match(cleaned):
        raise IntegrityError(
            f"Invalid project_id {project_id!r}: use 1-64 chars of [A-Za-z0-9_-], starting with alphanumeric."
        )
    return cleaned


def resolve_section(section: str) -> str:
    """Resolve either a §N code or a plain-English alias (e.g. 'decisions' -> '§8')."""
    if not section:
        return "§8"
    raw = section.strip()
    if raw in REGISTER_TITLES:
        return raw
    low = raw.lower()
    if low in REGISTER_ALIASES:
        return REGISTER_ALIASES[low]
    if low.isdigit() and f"§{low}" in REGISTER_TITLES:
        return f"§{low}"
    raise IntegrityError(
        f"Unknown register {section!r}. Use §1..§10 or one of: {', '.join(sorted(REGISTER_ALIASES))}."
    )


def _fsync_dir(directory: Path) -> None:
    """Best-effort directory fsync so rename durability survives power loss."""
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _full_fsync(fd: int) -> None:
    """Flush file data to durable storage (uses F_FULLFSYNC on macOS when available)."""
    if fcntl is not None and hasattr(fcntl, "F_FULLFSYNC"):
        try:
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
        except OSError:
            pass
    os.fsync(fd)


class StewardEngine:
    """Clean-room, local-first Steward state engine for a single project."""

    def __init__(
        self,
        state_dir: Path | str = ".steward",
        project_id: str = "default",
        active_cycle: str = "C1",
    ) -> None:
        self.project_id = validate_project_id(project_id)
        self.root_dir = Path(state_dir).expanduser().resolve()
        self.project_dir = self.root_dir / self.project_id
        self.state_path = self.project_dir / "active_state.json"
        self.lock_path = self.project_dir / "active_state.lock"
        self.anchor_path = self.project_dir / "ANCHOR.md"
        self.default_cycle = active_cycle
        self.gate = CapabilityGate(self.project_dir, self.project_id)

        self._ensure_initialized()

    @contextlib.contextmanager
    def tier_lock(self) -> Iterator[None]:
        """Acquire a reentrant process + OS-level exclusive flock on active_state.lock."""
        self.project_dir.mkdir(parents=True, exist_ok=True)
        key = str(self.lock_path)
        with _PROC_LOCK_GUARD:
            slot = _PROC_LOCKS.get(key)
            if slot is None:
                slot = {"rlock": threading.RLock(), "depth": 0, "fh": None}
                _PROC_LOCKS[key] = slot

        slot["rlock"].acquire()
        try:
            if slot["depth"] == 0:
                fh = open(self.lock_path, "a+", encoding="utf-8")
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                slot["fh"] = fh
            slot["depth"] += 1
            try:
                yield
            finally:
                slot["depth"] -= 1
                if slot["depth"] == 0:
                    fh = slot["fh"]
                    slot["fh"] = None
                    if fh is not None:
                        try:
                            if fcntl is not None:
                                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                        finally:
                            fh.close()
        finally:
            slot["rlock"].release()

    def _empty_state(self) -> Dict[str, Any]:
        now = utc_now_iso()
        registers: Dict[str, Dict[str, Any]] = {}
        for sec, title in REGISTER_TITLES.items():
            registers[sec] = {"title": title, "entries": []}
        registers["§1"]["entries"] = [
            {"id": "SUB-PROJECT", "key": "project_id", "value": self.project_id, "updated_at": now},
            {"id": "SUB-SCHEMA", "key": "schema_version", "value": "steward-5.4-public", "updated_at": now},
        ]
        registers["§3"]["entries"] = [
            {
                "id": "FOCUS-ACTIVE",
                "status": "INITIALIZED",
                "presenting_challenge": "None",
                "hypothesis": "N/A",
                "success_condition": "N/A",
                "next_action": "Awaiting task",
                "updated_at": now,
            }
        ]
        state: Dict[str, Any] = {
            "schema_version": "steward-5.4-public",
            "project_id": self.project_id,
            "active_cycle": self.default_cycle,
            "created_at": now,
            "updated_at": now,
            "counters": {"m": 0, "dec": 0, "prop": 0},
            "registers": registers,
            "proposals": [],
            "audit_log": [],
        }
        self._append_audit(state, "INIT", {"project_id": self.project_id, "cycle": self.default_cycle})
        return state

    def _ensure_initialized(self) -> None:
        with self.tier_lock():
            if not self.state_path.exists():
                state = self._empty_state()
                self._save_state_locked(state)

    def _load_state_locked(self) -> Dict[str, Any]:
        if not self.state_path.is_file():
            raise IntegrityError(f"State ledger missing at {self.state_path}")
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise IntegrityError(f"State ledger corrupt at {self.state_path}: {exc}") from exc
        if data.get("project_id") != self.project_id:
            raise IntegrityError(
                f"Ledger project_id mismatch: file has {data.get('project_id')!r}, expected {self.project_id!r}."
            )
        return data

    def _save_state_locked(self, state: Dict[str, Any]) -> None:
        state["updated_at"] = utc_now_iso()
        self.project_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.project_dir / f".active_state.{os.getpid()}.{threading.get_ident()}.tmp"
        encoded = json.dumps(state, indent=2, ensure_ascii=False).encode("utf-8")
        try:
            with open(tmp, "wb") as fh:
                fh.write(encoded)
                fh.flush()
                _full_fsync(fh.fileno())
            os.replace(tmp, self.state_path)
            _fsync_dir(self.project_dir)
        except OSError as exc:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise LedgerWriteError(f"Failed to save ledger atomically to {self.state_path}: {exc}") from exc

    def _append_audit(self, state: Dict[str, Any], action: str, details: Dict[str, Any]) -> Dict[str, Any]:
        log: List[Dict[str, Any]] = state.setdefault("audit_log", [])
        index = len(log) + 1
        prev_hash = log[-1]["hash"] if log else "0" * 64
        entry_body = {
            "index": index,
            "timestamp": utc_now_iso(),
            "cycle": state.get("active_cycle", self.default_cycle),
            "action": action,
            "details": details,
            "prev_hash": prev_hash,
        }
        entry_hash = sha256_bytes(canonical_bytes(entry_body))
        entry_body["hash"] = entry_hash
        log.append(entry_body)
        return entry_body

    # ------------------------------------------------------------------
    # Read / Query Operations (never dump entire ledger blindly)
    # ------------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        """Return a lightweight (~100-token) snapshot of current project state."""
        with self.tier_lock():
            state = self._load_state_locked()
            regs = state["registers"]
            counts = {sec: len(regs[sec]["entries"]) for sec in REGISTER_TITLES}
            open_debt = [d for d in regs["§7"]["entries"] if isinstance(d, dict) and d.get("status") == "OPEN"]
            open_proposals = [p for p in state.get("proposals", []) if isinstance(p, dict) and p.get("status") == "OPEN"]
            focus = regs["§3"]["entries"][-1] if regs["§3"]["entries"] else {}
            if not isinstance(focus, dict):
                focus = {}
            recent_decisions = [
                {
                    "id": e.get("id") or e.get("key", "?"),
                    "title": e.get("title", ""),
                    "cycle": e.get("cycle", ""),
                }
                for e in regs["§8"]["entries"][-3:]
                if isinstance(e, dict)
            ]
            audit_len = len(state.get("audit_log", []))
            return {
                "project_id": self.project_id,
                "state_dir": str(self.project_dir),
                "active_cycle": state.get("active_cycle"),
                "updated_at": state.get("updated_at"),
                "focus": {
                    "status": focus.get("status"),
                    "presenting_challenge": focus.get("presenting_challenge"),
                    "next_action": focus.get("next_action"),
                },
                "counts": {
                    "decisions": counts["§8"],
                    "open_debt": len(open_debt),
                    "total_debt": counts["§7"],
                    "verified_components": counts["§2"],
                    "open_proposals": len(open_proposals),
                    "audit_entries": audit_len,
                },
                "register_counts": counts,
                "recent_decisions": recent_decisions,
                "open_debt_ids": [d.get("id") or d.get("key", "?") for d in open_debt[:10]],
            }

    def query(
        self,
        *,
        section: str = "decisions",
        mode: str = "recent",
        key_or_id: Optional[str] = None,
        search_term: Optional[str] = None,
        limit: int = 10,
    ) -> Dict[str, Any]:
        """Sliced read across any register or proposals without ingesting the whole ledger."""
        limit = max(1, min(int(limit or 10), 100))
        with self.tier_lock():
            state = self._load_state_locked()
            regs = state["registers"]

            if mode == "counts":
                return {
                    "project_id": self.project_id,
                    "register_counts": {sec: len(regs[sec]["entries"]) for sec in REGISTER_TITLES},
                    "open_proposals": len([p for p in state.get("proposals", []) if p.get("status") == "OPEN"]),
                    "audit_entries": len(state.get("audit_log", [])),
                }

            if mode == "proposals" or section.strip().lower() == "proposals":
                props = list(reversed(state.get("proposals", [])))
                return {
                    "project_id": self.project_id,
                    "section": "proposals",
                    "total": len(props),
                    "entries": props[:limit],
                }

            if mode == "open_debt":
                open_debt = [d for d in regs["§7"]["entries"] if d.get("status") == "OPEN"]
                return {
                    "project_id": self.project_id,
                    "section": "§7",
                    "mode": "open_debt",
                    "total": len(open_debt),
                    "entries": list(reversed(open_debt))[:limit],
                }

            sec = resolve_section(section)
            entries: List[Dict[str, Any]] = regs[sec]["entries"]

            if mode == "entry":
                if not key_or_id:
                    raise IntegrityError("mode='entry' requires key_or_id.")
                target = key_or_id.strip()
                matches = [
                    e for e in entries if e.get("id") == target or e.get("key") == target or e.get("name") == target
                ]
                return {
                    "project_id": self.project_id,
                    "section": sec,
                    "key_or_id": target,
                    "found": bool(matches),
                    "entry": matches[-1] if matches else None,
                }

            if mode == "search":
                if not search_term or not search_term.strip():
                    raise IntegrityError("mode='search' requires search_term.")
                needle = search_term.strip().lower()
                hits = [e for e in reversed(entries) if needle in json.dumps(e, ensure_ascii=False).lower()]
                return {
                    "project_id": self.project_id,
                    "section": sec,
                    "query": search_term,
                    "total_matches": len(hits),
                    "entries": hits[:limit],
                }

            # Default: recent
            recent = list(reversed(entries))[:limit]
            return {
                "project_id": self.project_id,
                "section": sec,
                "title": REGISTER_TITLES[sec],
                "total": len(entries),
                "entries": recent,
            }

    # ------------------------------------------------------------------
    # Commitments, Debt, and Focus
    # ------------------------------------------------------------------

    def record_decision(
        self,
        *,
        title: str,
        rationale: str,
        cycle: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Append a cycle-anchored binding decision (DEC-NNNN) to §8."""
        clean_title = (title or "").strip()
        clean_rationale = (rationale or "").strip()
        if len(clean_title) < 3:
            raise IntegrityError("Decision title must be at least 3 characters.")
        if len(clean_rationale) < 5:
            raise IntegrityError("Decision rationale must be at least 5 characters.")

        with self.tier_lock():
            state = self._load_state_locked()
            state["counters"]["dec"] = int(state["counters"].get("dec", 0)) + 1
            dec_id = f"DEC-{state['counters']['dec']:04d}"
            anchor_cycle = (cycle or state.get("active_cycle") or self.default_cycle).strip()
            entry = {
                "id": dec_id,
                "title": clean_title,
                "rationale": clean_rationale,
                "cycle": anchor_cycle,
                "tags": [str(t).strip() for t in (tags or []) if str(t).strip()],
                "created_at": utc_now_iso(),
            }
            state["registers"]["§8"]["entries"].append(entry)
            self._append_audit(state, "RECORD_DECISION", {"id": dec_id, "title": clean_title, "cycle": anchor_cycle})
            self._save_state_locked(state)
            return entry

    def record_debt(
        self,
        *,
        debt_id: str,
        description: str,
        blocker: str = "",
        target_cycle: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Log an open technical debt or constraint in §7 (no silent overwrites)."""
        clean_id = (debt_id or "").strip()
        clean_desc = (description or "").strip()
        if not clean_id or len(clean_id) < 2:
            raise IntegrityError("debt_id must be at least 2 characters (e.g. 'DEBT-AUTH-RACE').")
        if len(clean_desc) < 5:
            raise IntegrityError("Debt description must be at least 5 characters.")

        with self.tier_lock():
            state = self._load_state_locked()
            entries = state["registers"]["§7"]["entries"]
            if any(e.get("id") == clean_id for e in entries):
                raise IntegrityError(f"Debt ID {clean_id!r} already exists in §7. Use a distinct ID or resolve it.")
            entry = {
                "id": clean_id,
                "description": clean_desc,
                "blocker": (blocker or "").strip(),
                "target_cycle": (target_cycle or state.get("active_cycle") or self.default_cycle).strip(),
                "status": "OPEN",
                "created_at": utc_now_iso(),
                "resolved_at": None,
                "resolution_note": "",
            }
            entries.append(entry)
            self._append_audit(state, "RECORD_DEBT", {"id": clean_id})
            self._save_state_locked(state)
            return entry

    def resolve_debt(self, *, debt_id: str, resolution_note: str) -> Dict[str, Any]:
        """Resolve an OPEN debt item in §7 inline (never deletes the row)."""
        clean_id = (debt_id or "").strip()
        clean_note = (resolution_note or "").strip()
        if len(clean_note) < 5:
            raise IntegrityError("resolution_note must explain how the debt was verified/resolved (>= 5 chars).")

        with self.tier_lock():
            state = self._load_state_locked()
            for entry in state["registers"]["§7"]["entries"]:
                if entry.get("id") == clean_id:
                    if entry.get("status") == "RESOLVED":
                        raise IntegrityError(f"Debt {clean_id!r} is already RESOLVED.")
                    entry["status"] = "RESOLVED"
                    entry["resolved_at"] = utc_now_iso()
                    entry["resolution_note"] = clean_note
                    self._append_audit(state, "RESOLVE_DEBT", {"id": clean_id, "resolution_note": clean_note[:160]})
                    self._save_state_locked(state)
                    return entry
            raise IntegrityError(f"Debt ID {clean_id!r} not found in §7.")

    def set_focus(
        self,
        *,
        presenting_challenge: str,
        status: str = "ACTIVE",
        hypothesis: str = "",
        success_condition: str = "",
        next_action: str = "",
        active_cycle: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Update §3 Active Focus (single-slot current working context)."""
        clean_challenge = (presenting_challenge or "").strip()
        if not clean_challenge:
            raise IntegrityError("presenting_challenge cannot be empty.")

        with self.tier_lock():
            state = self._load_state_locked()
            if active_cycle and active_cycle.strip():
                state["active_cycle"] = active_cycle.strip()
            focus = {
                "id": "FOCUS-ACTIVE",
                "status": (status or "ACTIVE").strip().upper(),
                "presenting_challenge": clean_challenge,
                "hypothesis": (hypothesis or "N/A").strip(),
                "success_condition": (success_condition or "N/A").strip(),
                "next_action": (next_action or "Continue execution").strip(),
                "updated_at": utc_now_iso(),
            }
            state["registers"]["§3"]["entries"] = [focus]
            self._append_audit(
                state,
                "SET_FOCUS",
                {"status": focus["status"], "presenting_challenge": clean_challenge[:120]},
            )
            self._save_state_locked(state)
            return focus

    # ------------------------------------------------------------------
    # Two-Tier Commit: Proposals (Tier 1) & Gated Promotions (Tier 2)
    # ------------------------------------------------------------------

    def propose(
        self,
        *,
        name: str,
        description: str,
        evidence: str = "",
        artifact_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Tier-1 write: cheap, unvalidated proposal. Never modifies canonical §2."""
        clean_name = (name or "").strip()
        clean_desc = (description or "").strip()
        if len(clean_name) < 2 or len(clean_desc) < 5:
            raise IntegrityError("Proposal requires name (>= 2 chars) and description (>= 5 chars).")

        with self.tier_lock():
            state = self._load_state_locked()
            state["counters"]["prop"] = int(state["counters"].get("prop", 0)) + 1
            prop_id = f"PROP-{state['counters']['prop']:04d}"
            proposal = {
                "id": prop_id,
                "name": clean_name,
                "description": clean_desc,
                "evidence": (evidence or "").strip(),
                "artifact_path": (artifact_path or "").strip(),
                "status": "OPEN",
                "promoted_to": None,
                "created_at": utc_now_iso(),
            }
            state.setdefault("proposals", []).append(proposal)
            self._append_audit(state, "PROPOSE", {"id": prop_id, "name": clean_name})
            self._save_state_locked(state)
            return proposal

    def adjudicate(
        self,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
        evidence: Optional[str] = None,
        proposal_id: Optional[str] = None,
        promotion_basis: str = "admit",
        artifact_path: Optional[str] = None,
        source_hash: Optional[str] = None,
        attestor: Optional[str] = None,
        parent_m_number: Optional[str] = None,
        verified_delta: Optional[float] = None,
        mint: bool = True,
    ) -> Dict[str, Any]:
        """Run the fail-closed Capability Gate on a proposal or explicit fields."""
        with self.tier_lock():
            state = self._load_state_locked()
            if proposal_id:
                prop = next((p for p in state.get("proposals", []) if p.get("id") == proposal_id.strip()), None)
                if prop is None:
                    raise IntegrityError(f"Proposal {proposal_id!r} not found.")
                name = name or prop["name"]
                description = description or prop["description"]
                evidence = evidence or prop["evidence"]
                artifact_path = artifact_path or (prop.get("artifact_path") or None)

        return self.gate.adjudicate(
            name=name or "",
            description=description or "",
            evidence=evidence or "",
            promotion_basis=promotion_basis,
            artifact_path=artifact_path,
            source_hash=source_hash,
            attestor=attestor,
            parent_m_number=parent_m_number,
            verified_delta=verified_delta,
            mint=mint,
        )

    def promote(
        self,
        *,
        gate_token: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        evidence: Optional[str] = None,
        proposal_id: Optional[str] = None,
        source_hash: Optional[str] = None,
        superseded_use_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Tier-2 canonical §2 write behind fail-closed v2 token verification (commit-then-spend)."""
        with self.tier_lock():
            state = self._load_state_locked()
            prop = None
            if proposal_id:
                prop = next((p for p in state.get("proposals", []) if p.get("id") == proposal_id.strip()), None)
                if prop is None:
                    raise IntegrityError(f"Proposal {proposal_id!r} not found.")
                name = name or prop["name"]
                description = description or prop["description"]
                evidence = evidence or prop["evidence"]

            clean_name = (name or "").strip()
            clean_desc = (description or "").strip()
            clean_ev = (evidence or "").strip()

            try:
                verdict_body = self.gate.verify_token(
                    token=gate_token,
                    name=clean_name,
                    description=clean_desc,
                    evidence=clean_ev,
                    source_hash=source_hash,
                )
            except GateRefused as exc:
                raise GateRequired(str(exc)) from exc

            # Prevent silent same-name overwrite unless explicitly superseding
            existing_m = state["registers"]["§2"]["entries"]
            for prev in existing_m:
                if prev.get("name", "").strip().lower() == clean_name.lower():
                    if not superseded_use_name:
                        raise IntegrityError(
                            f"NAME_EXISTS: {clean_name!r} is already canonical as {prev['id']}. "
                            "Pass superseded_use_name to retire the previous version explicitly."
                        )

            state["counters"]["m"] = int(state["counters"].get("m", 0)) + 1
            m_number = f"M{state['counters']['m']}"
            now = utc_now_iso()

            content_hash = sha256_bytes(
                canonical_bytes(
                    {
                        "id": m_number,
                        "name": clean_name,
                        "description": clean_desc,
                        "evidence": clean_ev,
                        "source_hash": verdict_body["source_hash"],
                    }
                )
            )[:16]

            entry = {
                "id": m_number,
                "name": clean_name,
                "description": clean_desc,
                "evidence": clean_ev,
                "status": "ACTIVE",
                "promoted_in_cycle": state.get("active_cycle", self.default_cycle),
                "promotion_basis": verdict_body["promotion_basis"],
                "source_hash": verdict_body["source_hash"],
                "artifact_pinned": verdict_body["artifact_pinned"],
                "snapshot_sha256": verdict_body.get("snapshot_sha256", ""),
                "gate_token": gate_token,
                "content_hash": content_hash,
                "created_at": now,
            }
            existing_m.append(entry)

            if superseded_use_name and superseded_use_name.strip():
                state["registers"]["§4"]["entries"].append(
                    {
                        "id": f"RET-{m_number}",
                        "retired_name": superseded_use_name.strip(),
                        "superseded_by": m_number,
                        "cycle": state.get("active_cycle", self.default_cycle),
                        "retired_at": now,
                    }
                )

            if prop is not None:
                prop["status"] = "PROMOTED"
                prop["promoted_to"] = m_number

            self._append_audit(
                state,
                "PROMOTE_MECHANISM",
                {
                    "m_number": m_number,
                    "name": clean_name,
                    "promotion_basis": verdict_body["promotion_basis"],
                    "gate_token": gate_token[:16],
                    "content_hash": content_hash,
                },
            )

            # COMMIT-THEN-SPEND: durable ledger write happens BEFORE marking token spent,
            # so a crash never produces an orphan spent token with no §2 commit.
            self._save_state_locked(state)
            self.gate.consume_token(gate_token, m_number)
            return entry

    # ------------------------------------------------------------------
    # Forensics / Integrity Verification
    # ------------------------------------------------------------------

    def verify(self) -> Dict[str, Any]:
        """Verify the audit hash chain, register shapes, and spent gate tokens."""
        with self.tier_lock():
            state = self._load_state_locked()
            errors: List[str] = []

            # 1. Audit hash chain verification (genesis -> tip)
            log = state.get("audit_log", [])
            prev_hash = "0" * 64
            for i, item in enumerate(log, start=1):
                if item.get("index") != i:
                    errors.append(f"Audit index discontinuity at position {i}: got {item.get('index')!r}")
                if item.get("prev_hash") != prev_hash:
                    errors.append(f"Audit chain break at index {i}: prev_hash mismatch.")
                body = {k: v for k, v in item.items() if k != "hash"}
                expected = sha256_bytes(canonical_bytes(body))
                if item.get("hash") != expected:
                    errors.append(f"Audit hash mismatch at index {i}: tampered or corrupted entry.")
                prev_hash = item.get("hash", "")

            # 2. Register completeness
            regs = state.get("registers", {})
            for sec in REGISTER_TITLES:
                if sec not in regs or not isinstance(regs[sec].get("entries"), list):
                    errors.append(f"Register {sec} missing or malformed.")

            # 3. Verify every canonical §2 promotion cites a real spent gate token
            m_entries = regs.get("§2", {}).get("entries", [])
            verified_tokens = 0
            for m in m_entries:
                tok = m.get("gate_token")
                if not tok:
                    errors.append(f"Canonical entry {m.get('id')} has no gate_token.")
                    continue
                v_path = self.gate.verdict_dir / f"{tok}.json"
                u_path = self.gate.verdict_dir / f"{tok}.used.json"
                if not v_path.is_file():
                    errors.append(f"Canonical entry {m.get('id')} references missing verdict token {tok[:16]}...")
                    continue
                if not u_path.is_file():
                    errors.append(f"Canonical entry {m.get('id')} token {tok[:16]}... is not marked spent.")
                    continue
                try:
                    tbody = json.loads(v_path.read_text(encoding="utf-8"))
                    claimed = tbody.pop("token", None)
                    if claimed != tok or sha256_bytes(canonical_bytes(tbody)) != tok:
                        errors.append(f"Spent verdict token {tok[:16]}... for {m.get('id')} failed self-hash check.")
                        continue
                    verified_tokens += 1
                except (OSError, json.JSONDecodeError) as exc:
                    errors.append(f"Corrupt verdict token for {m.get('id')}: {exc}")

            return {
                "ok": len(errors) == 0,
                "project_id": self.project_id,
                "audit_entries_checked": len(log),
                "canonical_mechanisms_checked": len(m_entries),
                "gate_tokens_verified": verified_tokens,
                "errors": errors,
            }
