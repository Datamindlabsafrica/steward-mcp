"""Fail-closed Capability Gate (v2 content-bound single-use tokens + C5E byte snapshots).

Two-tier commit boundary:
  - Tier 1 (Proposals): cheap, unvalidated drafts anyone or any model can write.
  - Tier 2 (Canonical): requires a single-use, tamper-evident, TTL-bounded v2 token
    issued by this gate and bound to the exact payload text + artifact snapshot bytes.

Zero external dependencies (Python 3.10+ stdlib only).
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class GateRefused(Exception):
    """Raised when the gate refuses to issue a verdict token."""


TOKEN_VERSION = 2

# Per-basis token lifetimes (seconds). Expired tokens are refused at spend time.
TOKEN_TTL_SECONDS: Dict[str, int] = {
    "admit": 24 * 3600,     # 24 hours
    "inherit": 1 * 3600,    # 1 hour
    "human": 24 * 3600,     # 24 hours
}

VALID_BASES = frozenset(TOKEN_TTL_SECONDS.keys())
HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
MIN_EVIDENCE_CHARS = 10

CHECK_LABELS = (
    "C1_IDENTITY",
    "C2_EVIDENCE",
    "C3_ARTIFACT",
    "C4_BASIS",
)


def utc_now() -> datetime:
    """Return a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return utc_now().isoformat(timespec="seconds")


def parse_aware_utc(ts: str) -> datetime:
    """Parse an ISO-8601 timestamp and refuse naive (timezone-less) timestamps."""
    if not isinstance(ts, str) or not ts.strip():
        raise ValueError("Empty or non-string timestamp")
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"Naive timestamp refused: {ts!r}")
    return dt.astimezone(timezone.utc)


def canonical_bytes(obj: Any) -> bytes:
    """Deterministic UTF-8 canonical JSON encoding for hashing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def payload_sha256(name: str, description: str, evidence: str) -> str:
    """Hash the canonical promotion payload text so a token cannot be reused on edited text."""
    return sha256_bytes(
        canonical_bytes(
            {
                "name": name.strip(),
                "description": description.strip(),
                "evidence": evidence.strip(),
            }
        )
    )


def contract_surface() -> Dict[str, Any]:
    """Project the semantic contract surface of this gate (not comments/whitespace).

    Tokens bind to `contract_hash()`, so harmless comment edits do not churn tokens,
    while any change to checks, TTLs, token version, or adjudication signature does.
    """
    return {
        "token_version": TOKEN_VERSION,
        "check_labels": list(CHECK_LABELS),
        "token_ttl_seconds": dict(sorted(TOKEN_TTL_SECONDS.items())),
        "min_evidence_chars": MIN_EVIDENCE_CHARS,
        "adjudicate_args": list(inspect.signature(CapabilityGate.adjudicate).parameters.keys()),
        "verify_args": list(inspect.signature(CapabilityGate.verify_token).parameters.keys()),
    }


def contract_hash() -> str:
    """SHA-256 of the gate's semantic contract surface."""
    return sha256_bytes(canonical_bytes(contract_surface()))


def atomic_write_json(path: Path, data: Any) -> None:
    """Atomically write JSON with fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    encoded = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
    with open(tmp, "wb") as fh:
        fh.write(encoded)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


class CapabilityGate:
    """Fail-closed adjudication gate that mints and verifies v2 single-use promotion tokens."""

    def __init__(self, state_dir: Path, project_id: str) -> None:
        self.state_dir = Path(state_dir).resolve()
        self.project_id = project_id
        self.verdict_dir = self.state_dir / "gate_verdicts"
        self.snapshot_dir = self.state_dir / "gate_snapshots"
        self.revocation_dir = self.state_dir / "gate_revocations"

    def freeze_snapshot(self, artifact_path: Path) -> Tuple[str, Path]:
        """Freeze an immutable byte-exact snapshot of artifact_path (C5E)."""
        src = Path(artifact_path).resolve()
        if not src.is_file():
            raise GateRefused(f"Artifact path does not exist or is not a file: {artifact_path}")
        digest = sha256_file(src)
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        blob_path = self.snapshot_dir / f"{digest}.blob"
        if not blob_path.exists():
            tmp = self.snapshot_dir / f".{digest}.{os.getpid()}.tmp"
            shutil.copyfile(src, tmp)
            with open(tmp, "rb") as fh:
                os.fsync(fh.fileno())
            os.replace(tmp, blob_path)
        return digest, blob_path

    def adjudicate(
        self,
        *,
        name: str,
        description: str,
        evidence: str,
        promotion_basis: str = "admit",
        artifact_path: Optional[str] = None,
        source_hash: Optional[str] = None,
        attestor: Optional[str] = None,
        parent_m_number: Optional[str] = None,
        verified_delta: Optional[float] = None,
        mint: bool = True,
    ) -> Dict[str, Any]:
        """Run all fail-closed checks. If all pass and mint=True, write and return a v2 token."""
        checks: List[Dict[str, Any]] = []
        all_passed = True

        def record(label: str, passed: bool, detail: str) -> None:
            nonlocal all_passed
            checks.append({"check": label, "passed": passed, "detail": detail})
            if not passed:
                all_passed = False

        # C1_IDENTITY
        clean_name = (name or "").strip()
        clean_desc = (description or "").strip()
        if len(clean_name) < 2:
            record("C1_IDENTITY", False, "Component name must be at least 2 characters.")
        elif len(clean_desc) < 5:
            record("C1_IDENTITY", False, "Description must be at least 5 characters.")
        else:
            record("C1_IDENTITY", True, f"Identity valid: {clean_name!r}")

        # C2_EVIDENCE
        clean_evidence = (evidence or "").strip()
        placeholder_tokens = {"todo", "tbd", "none", "n/a", "test", "works", "done"}
        if len(clean_evidence) < MIN_EVIDENCE_CHARS or clean_evidence.lower() in placeholder_tokens:
            record(
                "C2_EVIDENCE",
                False,
                f"Evidence must be concrete verification proof (>= {MIN_EVIDENCE_CHARS} chars, not a placeholder).",
            )
        else:
            record("C2_EVIDENCE", True, f"Evidence provided ({len(clean_evidence)} chars).")

        # C3_ARTIFACT (C5E byte snapshot pinning)
        pinned_hash = ""
        snapshot_sha = ""
        snapshot_rel = ""
        artifact_pinned = False

        if artifact_path:
            ap = Path(artifact_path).expanduser()
            if not ap.is_file():
                record("C3_ARTIFACT", False, f"Declared artifact_path not found: {artifact_path}")
            else:
                actual_hash = sha256_file(ap)
                if source_hash and source_hash.lower() != actual_hash.lower():
                    record(
                        "C3_ARTIFACT",
                        False,
                        f"Artifact hash mismatch: declared {source_hash[:16]}... != on-disk {actual_hash[:16]}...",
                    )
                else:
                    snap_sha, snap_path = self.freeze_snapshot(ap)
                    pinned_hash = snap_sha
                    snapshot_sha = snap_sha
                    snapshot_rel = os.path.relpath(snap_path, self.state_dir)
                    artifact_pinned = True
                    record("C3_ARTIFACT", True, f"Frozen byte snapshot pinned: {snap_sha[:16]}...")
        elif source_hash:
            if not HEX64_RE.match(source_hash.strip()):
                record("C3_ARTIFACT", False, "source_hash must be a valid 64-character hex SHA-256.")
            else:
                pinned_hash = source_hash.strip().lower()
                record("C3_ARTIFACT", True, f"Declared source_hash accepted (UNPINNED, no artifact_path): {pinned_hash[:16]}...")
        else:
            # Allow evidence-only admissions when no file artifact is declared,
            # binding source_hash to the evidence+payload digest so provenance is still explicit.
            pinned_hash = payload_sha256(clean_name, clean_desc, clean_evidence)
            record("C3_ARTIFACT", True, f"No artifact_path supplied; bound to payload hash {pinned_hash[:16]}... (UNPINNED).")

        # C4_BASIS
        basis = (promotion_basis or "admit").strip().lower()
        if basis not in VALID_BASES:
            record("C4_BASIS", False, f"Invalid promotion_basis {basis!r}. Must be one of {sorted(VALID_BASES)}.")
        elif basis == "human":
            if not attestor or len(attestor.strip()) < 2:
                record("C4_BASIS", False, "promotion_basis='human' requires a non-empty attestor name/handle.")
            else:
                record("C4_BASIS", True, f"Human-attested basis by {attestor.strip()!r}.")
        elif basis == "inherit":
            if not parent_m_number or not parent_m_number.strip():
                record("C4_BASIS", False, "promotion_basis='inherit' requires parent_m_number.")
            elif verified_delta is None or float(verified_delta) <= 0.0:
                record("C4_BASIS", False, "promotion_basis='inherit' requires strictly positive verified_delta > 0.")
            else:
                record(
                    "C4_BASIS",
                    True,
                    f"Strict-improvement inheritance over {parent_m_number.strip()} (delta={float(verified_delta):+.6f}).",
                )
        else:
            record("C4_BASIS", True, "Local admission basis ('admit').")

        verdict = "ALLOW" if all_passed else "BLOCK"
        result: Dict[str, Any] = {
            "verdict": verdict,
            "project_id": self.project_id,
            "name": clean_name,
            "promotion_basis": basis,
            "checks": checks,
            "minted": False,
            "token": None,
        }

        if verdict != "ALLOW" or not mint:
            return result

        p_sha = payload_sha256(clean_name, clean_desc, clean_evidence)
        issued_at = utc_now_iso()
        ttl = TOKEN_TTL_SECONDS[basis]
        body: Dict[str, Any] = {
            "token_version": TOKEN_VERSION,
            "verdict": "ALLOW",
            "project_id": self.project_id,
            "name": clean_name,
            "payload_sha256": p_sha,
            "source_hash": pinned_hash,
            "artifact_pinned": artifact_pinned,
            "snapshot_sha256": snapshot_sha,
            "snapshot_path": snapshot_rel,
            "promotion_basis": basis,
            "attestor": (attestor or "").strip(),
            "parent_m_number": (parent_m_number or "").strip(),
            "verified_delta": float(verified_delta) if verified_delta is not None else None,
            "issued_at": issued_at,
            "ttl_seconds": ttl,
            "gate_contract_hash": contract_hash(),
            "checks": checks,
        }
        token_id = sha256_bytes(canonical_bytes(body))
        body["token"] = token_id

        self.verdict_dir.mkdir(parents=True, exist_ok=True)
        token_path = self.verdict_dir / f"{token_id}.json"
        atomic_write_json(token_path, body)

        result["minted"] = True
        result["token"] = token_id
        result["issued_at"] = issued_at
        result["ttl_seconds"] = ttl
        result["source_hash"] = pinned_hash
        result["artifact_pinned"] = artifact_pinned
        return result

    def verify_token(
        self,
        *,
        token: Optional[str],
        name: str,
        description: str,
        evidence: str,
        source_hash: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fail-closed verification of a v2 gate token before canonical §2 promotion."""
        if not token or not isinstance(token, str):
            raise GateRefused(
                "GATE REQUIRED: promoting to canonical state requires an ALLOW token from steward_adjudicate."
            )
        if not HEX64_RE.match(token):
            raise GateRefused("GATE TOKEN MALFORMED: token must be a 64-char hex digest.")

        token_path = self.verdict_dir / f"{token}.json"
        if not token_path.is_file():
            revoked_path = self.revocation_dir / f"{token}.json"
            if revoked_path.is_file():
                raise GateRefused(f"GATE TOKEN REVOKED: {token[:16]}...")
            raise GateRefused(f"GATE TOKEN UNKNOWN: no verdict {token[:16]}... in {self.verdict_dir}")

        try:
            body = json.loads(token_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise GateRefused(f"GATE TOKEN CORRUPT: {exc}") from exc

        # 1. Self-hash tamper check
        claimed = body.pop("token", None)
        recomputed = sha256_bytes(canonical_bytes(body))
        if claimed != token or recomputed != token:
            raise GateRefused("GATE TOKEN TAMPERED: content does not hash to its token ID.")
        body["token"] = token

        # 2. Version & verdict check
        if body.get("token_version") != TOKEN_VERSION:
            raise GateRefused(f"GATE TOKEN VERSION REFUSED: expected v{TOKEN_VERSION}, got {body.get('token_version')!r}.")
        if body.get("verdict") != "ALLOW":
            raise GateRefused(f"GATE VERDICT WAS {body.get('verdict')!r}, not ALLOW.")

        # 3. Project & identity binding
        if body.get("project_id") != self.project_id:
            raise GateRefused(
                f"GATE TOKEN PROJECT MISMATCH: bound to {body.get('project_id')!r}, current project is {self.project_id!r}."
            )
        if body.get("name") != name.strip():
            raise GateRefused(f"GATE TOKEN NAME MISMATCH: bound to {body.get('name')!r}, promoting {name.strip()!r}.")

        # 4. Payload text binding (prevents editing description/evidence after adjudication)
        expected_payload_sha = payload_sha256(name, description, evidence)
        if body.get("payload_sha256") != expected_payload_sha:
            raise GateRefused(
                "GATE TOKEN PAYLOAD MISMATCH: name/description/evidence was modified after adjudication."
            )

        # 5. Source hash & C5E frozen snapshot integrity
        if source_hash and body.get("source_hash") != source_hash.strip().lower():
            raise GateRefused(
                f"GATE TOKEN SOURCE HASH MISMATCH: token pinned {str(body.get('source_hash'))[:16]}..., "
                f"caller passed {source_hash[:16]}..."
            )
        if body.get("artifact_pinned"):
            snap_rel = body.get("snapshot_path") or ""
            snap_expected = body.get("snapshot_sha256") or ""
            snap_path = (self.state_dir / snap_rel).resolve()
            if not str(snap_path).startswith(str(self.snapshot_dir)) or not snap_path.is_file():
                raise GateRefused("GATE SNAPSHOT MISSING: frozen artifact snapshot is gone.")
            if sha256_file(snap_path) != snap_expected:
                raise GateRefused("GATE SNAPSHOT TAMPERED: frozen artifact bytes do not match pinned SHA-256.")

        # 6. Gate contract hash binding
        if body.get("gate_contract_hash") != contract_hash():
            raise GateRefused("GATE CONTRACT CHANGED since this verdict was issued — re-adjudicate.")

        # 7. Aware UTC timestamp + TTL expiry
        try:
            issued_dt = parse_aware_utc(body.get("issued_at", ""))
        except ValueError as exc:
            raise GateRefused(f"GATE TOKEN TIMESTAMP INVALID: {exc}") from exc
        ttl = int(body.get("ttl_seconds") or 0)
        if ttl <= 0:
            raise GateRefused("GATE TOKEN TTL INVALID.")
        if utc_now() > issued_dt + timedelta(seconds=ttl):
            raise GateRefused(f"GATE TOKEN EXPIRED: issued {body.get('issued_at')}, ttl={ttl}s.")

        # 8. Single-use spent check
        spent_path = self.verdict_dir / f"{token}.used.json"
        if spent_path.is_file():
            raise GateRefused(f"GATE TOKEN ALREADY SPENT: {token[:16]}...")

        return body

    def consume_token(self, token: str, m_number: str) -> Dict[str, Any]:
        """Mark a verified token spent (idempotent for the same (token, m_number), refuses reuse)."""
        spent_path = self.verdict_dir / f"{token}.used.json"
        if spent_path.is_file():
            existing = json.loads(spent_path.read_text(encoding="utf-8"))
            if existing.get("m_number") == m_number:
                return existing
            raise GateRefused(
                f"GATE TOKEN ALREADY SPENT on {existing.get('m_number')!r}, cannot reuse for {m_number!r}."
            )
        receipt = {
            "token": token,
            "m_number": m_number,
            "project_id": self.project_id,
            "consumed_at": utc_now_iso(),
        }
        atomic_write_json(spent_path, receipt)
        return receipt

    def revoke_token(self, token: str, reason: str) -> Dict[str, Any]:
        """Revoke an unspent token by moving it out of gate_verdicts/ into gate_revocations/."""
        if not HEX64_RE.match(token):
            raise GateRefused("Invalid token format.")
        spent_path = self.verdict_dir / f"{token}.used.json"
        if spent_path.is_file():
            raise GateRefused("Cannot revoke a spent token: spent tokens are forensic evidence.")
        token_path = self.verdict_dir / f"{token}.json"
        if not token_path.is_file():
            raise GateRefused(f"Token {token[:16]}... not found in verdict store.")
        self.revocation_dir.mkdir(parents=True, exist_ok=True)
        dest = self.revocation_dir / f"{token}.json"
        os.replace(token_path, dest)
        sidecar = {
            "token": token,
            "revoked_at": utc_now_iso(),
            "reason": reason.strip() or "operator revocation",
        }
        atomic_write_json(self.revocation_dir / f"{token}.revoked.json", sidecar)
        return sidecar
