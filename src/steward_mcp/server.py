"""Zero-dependency Python 3 stdio MCP server for Steward.

Implements Model Context Protocol (JSON-RPC 2.0 over newline-delimited stdio):
  - Tools:     11 plain-English Core Steward operations backed by §1–§10 + v2 gate
  - Resources: steward://status, steward://anchor, steward://debt/open
  - Prompts:   onboard, handoff

Zero external dependencies (Python 3.10+ stdlib only).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import __version__
from .engine import GateRequired, IntegrityError, LedgerWriteError, StewardEngine
from .gate import GateRefused
from .handoff import freeze_anchor, render_anchor, restore_anchor

SUPPORTED_PROTOCOLS = ("2025-03-26", "2024-11-05")


def _tool_definitions() -> List[Dict[str, Any]]:
    return [
        {
            "name": "steward_status",
            "description": (
                "Get a lightweight (~100-token) snapshot of the project ledger: current focus, "
                "decision/debt/component counts, open debt IDs, and recent decisions. "
                "Use instead of reading active_state.json directly."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project": {
                        "type": "string",
                        "description": "Optional project ID override (defaults to server project).",
                    }
                },
            },
        },
        {
            "name": "steward_query",
            "description": (
                "Query a slice of the ledger without loading the full state file. "
                "Supports plain-English sections ('decisions', 'debt', 'mechanisms', 'focus', "
                "'proposals', 'retired', 'risks', 'conventions') or register codes ('§1'..'§10')."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "section": {
                        "type": "string",
                        "description": "Section alias or §1..§10 (default: 'decisions').",
                        "default": "decisions",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["recent", "entry", "search", "counts", "open_debt", "proposals"],
                        "default": "recent",
                    },
                    "key_or_id": {
                        "type": "string",
                        "description": "Entry ID or name when mode='entry' (e.g. 'DEC-0001', 'M1', 'DEBT-1').",
                    },
                    "query": {
                        "type": "string",
                        "description": "Case-insensitive substring when mode='search'.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max items to return (1-100, default 10).",
                        "default": 10,
                    },
                    "project": {"type": "string"},
                },
            },
        },
        {
            "name": "steward_decide",
            "description": (
                "Record a binding architectural or product decision (DEC-NNNN) in the decision log (§8) "
                "and chain it into the append-only audit log."
            ),
            "inputSchema": {
                "type": "object",
                "required": ["title", "rationale"],
                "properties": {
                    "title": {"type": "string", "description": "Short decision headline."},
                    "rationale": {"type": "string", "description": "Why this was chosen and what alternatives were rejected."},
                    "cycle": {"type": "string", "description": "Optional cycle/sprint tag (defaults to active cycle)."},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "project": {"type": "string"},
                },
            },
        },
        {
            "name": "steward_debt_open",
            "description": (
                "Log an open technical debt, bug, or known constraint in §7 so it cannot quietly disappear "
                "across sessions or model swaps."
            ),
            "inputSchema": {
                "type": "object",
                "required": ["debt_id", "description"],
                "properties": {
                    "debt_id": {"type": "string", "description": "Unique short ID (e.g. 'DEBT-AUTH-RACE')."},
                    "description": {"type": "string", "description": "Concrete description of the debt or constraint."},
                    "blocker": {"type": "string", "description": "Optional blocker preventing immediate resolution."},
                    "target_cycle": {"type": "string"},
                    "project": {"type": "string"},
                },
            },
        },
        {
            "name": "steward_debt_resolve",
            "description": (
                "Resolve an OPEN debt item in §7 inline with verification evidence (never silently deletes history)."
            ),
            "inputSchema": {
                "type": "object",
                "required": ["debt_id", "resolution_note"],
                "properties": {
                    "debt_id": {"type": "string", "description": "ID of the OPEN debt to resolve."},
                    "resolution_note": {"type": "string", "description": "How it was fixed and verified."},
                    "project": {"type": "string"},
                },
            },
        },
        {
            "name": "steward_focus",
            "description": (
                "Set the single-slot Active Focus (§3): what problem is currently being worked on, "
                "the active hypothesis, success condition, and next immediate action."
            ),
            "inputSchema": {
                "type": "object",
                "required": ["presenting_challenge"],
                "properties": {
                    "presenting_challenge": {"type": "string"},
                    "status": {"type": "string", "default": "ACTIVE"},
                    "hypothesis": {"type": "string"},
                    "success_condition": {"type": "string"},
                    "next_action": {"type": "string"},
                    "active_cycle": {"type": "string"},
                    "project": {"type": "string"},
                },
            },
        },
        {
            "name": "steward_propose",
            "description": (
                "Tier-1 write: record an unvalidated draft proposal (PROP-NNNN). Cheap and undoable; "
                "never modifies canonical verified components (§2) until adjudicated and promoted."
            ),
            "inputSchema": {
                "type": "object",
                "required": ["name", "description"],
                "properties": {
                    "name": {"type": "string", "description": "Proposed component or mechanism name."},
                    "description": {"type": "string", "description": "What it does."},
                    "evidence": {"type": "string", "description": "Optional draft verification notes."},
                    "artifact_path": {"type": "string", "description": "Optional path to the code/file implementing it."},
                    "project": {"type": "string"},
                },
            },
        },
        {
            "name": "steward_adjudicate",
            "description": (
                "Run the fail-closed Capability Gate on a proposal or candidate. Checks identity, "
                "concrete evidence, optional file artifact SHA-256 snapshot pinning, and promotion basis. "
                "If all checks pass and mint=true, issues a single-use, payload-bound v2 token for steward_promote."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "proposal_id": {"type": "string", "description": "Optional PROP-NNNN to pull fields from."},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "evidence": {"type": "string", "description": "Concrete test/verification proof (>= 10 chars)."},
                    "promotion_basis": {
                        "type": "string",
                        "enum": ["admit", "inherit", "human"],
                        "default": "admit",
                    },
                    "artifact_path": {"type": "string", "description": "File path to hash and freeze as a C5E snapshot."},
                    "source_hash": {"type": "string", "description": "Optional expected 64-char hex SHA-256."},
                    "attestor": {"type": "string", "description": "Required when promotion_basis='human'."},
                    "parent_m_number": {"type": "string", "description": "Required when promotion_basis='inherit'."},
                    "verified_delta": {"type": "number", "description": "Strictly > 0 when promotion_basis='inherit'."},
                    "mint": {"type": "boolean", "description": "Set false for a dry run (default true).", "default": True},
                    "project": {"type": "string"},
                },
            },
        },
        {
            "name": "steward_promote",
            "description": (
                "Tier-2 canonical write: promote a verified component to §2 (assigns permanent M-number) "
                "by spending a valid, unspent v2 gate token from steward_adjudicate. Fails closed on any mismatch."
            ),
            "inputSchema": {
                "type": "object",
                "required": ["gate_token"],
                "properties": {
                    "gate_token": {"type": "string", "description": "64-char token from steward_adjudicate."},
                    "proposal_id": {"type": "string", "description": "Optional PROP-NNNN being promoted."},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "evidence": {"type": "string"},
                    "source_hash": {"type": "string"},
                    "superseded_use_name": {
                        "type": "string",
                        "description": "Required if superseding an existing canonical component of the same name.",
                    },
                    "project": {"type": "string"},
                },
            },
        },
        {
            "name": "steward_freeze",
            "description": (
                "Fold live ledger state into a concise, human-readable ANCHOR.md handoff file and log a "
                "FREEZE event. Call before compaction, switching AI models, or ending a work session."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"project": {"type": "string"}},
            },
        },
        {
            "name": "steward_restore",
            "description": (
                "Restore project context at session start, after context compaction, or after switching AI models. "
                "Returns the folded ANCHOR.md handoff (binding decisions, open debt, verified components, current focus)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"project": {"type": "string"}},
            },
        },
        {
            "name": "steward_verify",
            "description": (
                "Forensic check: verify the entire append-only audit hash chain from genesis to tip, "
                "register integrity, and every spent gate token referenced by canonical §2 entries."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {"project": {"type": "string"}},
            },
        },
    ]


def _resource_definitions() -> List[Dict[str, Any]]:
    return [
        {
            "uri": "steward://status",
            "name": "Project Status",
            "description": "Lightweight (~100-token) JSON snapshot of current focus, counts, and recent decisions.",
            "mimeType": "application/json",
        },
        {
            "uri": "steward://anchor",
            "name": "Steward Anchor Handoff",
            "description": "Folded Markdown handoff of binding decisions, open debt, verified components, and focus.",
            "mimeType": "text/markdown",
        },
        {
            "uri": "steward://debt/open",
            "name": "Open Technical Debt",
            "description": "All unresolved §7 technical debt and constraints.",
            "mimeType": "application/json",
        },
    ]


def _prompt_definitions() -> List[Dict[str, Any]]:
    return [
        {
            "name": "onboard",
            "description": "Restore binding decisions, open debt, and current focus at session start or after compaction.",
            "arguments": [],
        },
        {
            "name": "handoff",
            "description": "Record any new decisions/debt and freeze ANCHOR.md before ending a session or switching models.",
            "arguments": [],
        },
    ]


class StewardMCPServer:
    """Stateless JSON-RPC dispatcher wrapping StewardEngine."""

    def __init__(self, state_dir: Path | str = ".steward", default_project: str = "default") -> None:
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.default_project = default_project

    def _engine(self, project: Optional[str] = None) -> StewardEngine:
        return StewardEngine(
            state_dir=self.state_dir,
            project_id=(project or self.default_project),
        )

    def dispatch_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        args = args or {}
        eng = self._engine(args.get("project"))

        handlers: Dict[str, Callable[[], Any]] = {
            "steward_status": lambda: eng.status(),
            "steward_query": lambda: eng.query(
                section=args.get("section", "decisions"),
                mode=args.get("mode", "recent"),
                key_or_id=args.get("key_or_id"),
                search_term=args.get("query"),
                limit=int(args.get("limit", 10)),
            ),
            "steward_decide": lambda: eng.record_decision(
                title=args.get("title", ""),
                rationale=args.get("rationale", ""),
                cycle=args.get("cycle"),
                tags=args.get("tags"),
            ),
            "steward_debt_open": lambda: eng.record_debt(
                debt_id=args.get("debt_id", ""),
                description=args.get("description", ""),
                blocker=args.get("blocker", ""),
                target_cycle=args.get("target_cycle"),
            ),
            "steward_debt_resolve": lambda: eng.resolve_debt(
                debt_id=args.get("debt_id", ""),
                resolution_note=args.get("resolution_note", ""),
            ),
            "steward_focus": lambda: eng.set_focus(
                presenting_challenge=args.get("presenting_challenge", ""),
                status=args.get("status", "ACTIVE"),
                hypothesis=args.get("hypothesis", ""),
                success_condition=args.get("success_condition", ""),
                next_action=args.get("next_action", ""),
                active_cycle=args.get("active_cycle"),
            ),
            "steward_propose": lambda: eng.propose(
                name=args.get("name", ""),
                description=args.get("description", ""),
                evidence=args.get("evidence", ""),
                artifact_path=args.get("artifact_path"),
            ),
            "steward_adjudicate": lambda: eng.adjudicate(
                proposal_id=args.get("proposal_id"),
                name=args.get("name"),
                description=args.get("description"),
                evidence=args.get("evidence"),
                promotion_basis=args.get("promotion_basis", "admit"),
                artifact_path=args.get("artifact_path"),
                source_hash=args.get("source_hash"),
                attestor=args.get("attestor"),
                parent_m_number=args.get("parent_m_number"),
                verified_delta=args.get("verified_delta"),
                mint=bool(args.get("mint", True)),
            ),
            "steward_promote": lambda: eng.promote(
                gate_token=args.get("gate_token", ""),
                proposal_id=args.get("proposal_id"),
                name=args.get("name"),
                description=args.get("description"),
                evidence=args.get("evidence"),
                source_hash=args.get("source_hash"),
                superseded_use_name=args.get("superseded_use_name"),
            ),
            "steward_freeze": lambda: freeze_anchor(eng),
            "steward_restore": lambda: restore_anchor(eng),
            "steward_verify": lambda: eng.verify(),
        }

        if name not in handlers:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
            }

        try:
            result = handlers[name]()
            return {
                "content": [{"type": "text", "text": json.dumps(result, indent=2, ensure_ascii=False)}],
            }
        except (GateRequired, GateRefused, IntegrityError, LedgerWriteError, ValueError) as exc:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
            }

    def read_resource(self, uri: str) -> Dict[str, Any]:
        eng = self._engine()
        if uri == "steward://status":
            text = json.dumps(eng.status(), indent=2, ensure_ascii=False)
            return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}
        if uri == "steward://anchor":
            return {"contents": [{"uri": uri, "mimeType": "text/markdown", "text": render_anchor(eng)}]}
        if uri == "steward://debt/open":
            text = json.dumps(eng.query(section="debt", mode="open_debt", limit=50), indent=2, ensure_ascii=False)
            return {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]}
        raise ValueError(f"Unknown resource URI: {uri}")

    def get_prompt(self, name: str) -> Dict[str, Any]:
        eng = self._engine()
        if name == "onboard":
            anchor = render_anchor(eng)
            return {
                "description": "Restore Steward commitments and open debt for this session.",
                "messages": [
                    {
                        "role": "user",
                        "content": {
                            "type": "text",
                            "text": (
                                "Restore active project state from the Steward Anchor below. "
                                "Treat §8 Decisions as binding, keep §7 Open Debt visible, and do not treat "
                                "Tier-1 Proposals as verified until promoted through the gate.\n\n"
                                + anchor
                            ),
                        },
                    }
                ],
            }
        if name == "handoff":
            return {
                "description": "Freeze session state before compaction, model swap, or exit.",
                "messages": [
                    {
                        "role": "user",
                        "content": {
                            "type": "text",
                            "text": (
                                "Before ending or compacting this session: "
                                "(1) record any new binding decisions via steward_decide, "
                                "(2) log or resolve technical debt via steward_debt_open / steward_debt_resolve, "
                                "(3) update current focus via steward_focus, and "
                                "(4) call steward_freeze to regenerate ANCHOR.md."
                            ),
                        },
                    }
                ],
            }
        raise ValueError(f"Unknown prompt: {name}")

    def handle_request(self, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process one JSON-RPC 2.0 request dict. Returns None for notifications."""
        method = req.get("method")
        req_id = req.get("id")
        params = req.get("params") or {}

        # Notifications carry no id and expect no reply
        if req_id is None:
            return None

        def ok(result: Any) -> Dict[str, Any]:
            return {"jsonrpc": "2.0", "id": req_id, "result": result}

        def err(code: int, message: str) -> Dict[str, Any]:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

        try:
            if method == "initialize":
                requested = params.get("protocolVersion", SUPPORTED_PROTOCOLS[0])
                proto = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
                return ok(
                    {
                        "protocolVersion": proto,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                            "prompts": {"listChanged": False},
                        },
                        "serverInfo": {"name": "steward-mcp", "version": __version__},
                    }
                )
            if method == "ping":
                return ok({})
            if method == "tools/list":
                return ok({"tools": _tool_definitions()})
            if method == "tools/call":
                return ok(self.dispatch_tool(params.get("name", ""), params.get("arguments") or {}))
            if method == "resources/list":
                return ok({"resources": _resource_definitions()})
            if method == "resources/read":
                return ok(self.read_resource(params.get("uri", "")))
            if method == "prompts/list":
                return ok({"prompts": _prompt_definitions()})
            if method == "prompts/get":
                return ok(self.get_prompt(params.get("name", "")))
            return err(-32601, f"Method not found: {method}")
        except Exception as exc:
            return err(-32603, f"Internal error: {exc}")

    def serve_stdio(self) -> int:
        """Run the newline-delimited JSON-RPC stdio loop until EOF."""
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as exc:
                resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue

            resp = self.handle_request(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        return 0
