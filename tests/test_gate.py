"""Tests for fail-closed CapabilityGate: v2 token bindings, C5E snapshots, replay, tamper, TTL, and revocation."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from steward_mcp.engine import GateRequired, IntegrityError, StewardEngine
from steward_mcp.gate import GateRefused, canonical_bytes, sha256_bytes


class TestCapabilityGate(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state_dir = self.root / ".steward"
        self.engine = StewardEngine(state_dir=self.state_dir, project_id="gate_test")
        self.artifact = self.root / "module.py"
        self.artifact.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_two_tier_commit_happy_path_with_snapshot(self) -> None:
        prop = self.engine.propose(
            name="Adder Module",
            description="Pure integer addition utility.",
            evidence="Unit tested with 10 edge cases in test_adder.py (10/10 passed).",
            artifact_path=str(self.artifact),
        )
        self.assertEqual(prop["id"], "PROP-0001")

        # Dry run mints nothing
        dry = self.engine.adjudicate(proposal_id="PROP-0001", mint=False)
        self.assertEqual(dry["verdict"], "ALLOW")
        self.assertFalse(dry["minted"])
        self.assertIsNone(dry["token"])

        # Real adjudication mints a v2 token + frozen C5E snapshot
        adj = self.engine.adjudicate(proposal_id="PROP-0001", mint=True)
        self.assertEqual(adj["verdict"], "ALLOW")
        self.assertTrue(adj["minted"])
        self.assertTrue(adj["artifact_pinned"])
        token = adj["token"]

        promoted = self.engine.promote(gate_token=token, proposal_id="PROP-0001")
        self.assertEqual(promoted["id"], "M1")
        self.assertTrue(promoted["artifact_pinned"])

        # Audit + spent token verification passes
        ver = self.engine.verify()
        self.assertTrue(ver["ok"], ver["errors"])
        self.assertEqual(ver["gate_tokens_verified"], 1)

        # Replay of the same token MUST fail closed
        with self.assertRaises(GateRequired):
            self.engine.promote(
                gate_token=token,
                name="Adder Module",
                description="Pure integer addition utility.",
                evidence="Unit tested with 10 edge cases in test_adder.py (10/10 passed).",
                superseded_use_name="Adder Module",
            )

    def test_gate_blocks_weak_evidence_and_bad_basis(self) -> None:
        bad_ev = self.engine.adjudicate(name="Weak", description="Some component", evidence="works")
        self.assertEqual(bad_ev["verdict"], "BLOCK")
        self.assertFalse(bad_ev["minted"])

        bad_human = self.engine.adjudicate(
            name="HumanGate",
            description="Requires explicit attestor",
            evidence="Reviewed by maintainer on 2026-11-21 with live run.",
            promotion_basis="human",
        )
        self.assertEqual(bad_human["verdict"], "BLOCK")

        bad_inherit = self.engine.adjudicate(
            name="InheritGate",
            description="Flat delta must block",
            evidence="Measured delta=0.0 across 20 trials.",
            promotion_basis="inherit",
            parent_m_number="M1",
            verified_delta=0.0,
        )
        self.assertEqual(bad_inherit["verdict"], "BLOCK")

    def test_payload_edit_after_adjudication_is_refused(self) -> None:
        adj = self.engine.adjudicate(
            name="Parser",
            description="Original description",
            evidence="Passed 15 parser regression tests.",
        )
        with self.assertRaises(GateRequired):
            self.engine.promote(
                gate_token=adj["token"],
                name="Parser",
                description="Quietly edited description after approval",
                evidence="Passed 15 parser regression tests.",
            )

    def test_tampered_snapshot_is_refused(self) -> None:
        adj = self.engine.adjudicate(
            name="PinnedMod",
            description="Frozen bytes module",
            evidence="Verified via cleanroom test suite.",
            artifact_path=str(self.artifact),
        )
        # Corrupt the frozen snapshot blob on disk
        blob = self.engine.gate.snapshot_dir / f"{adj['source_hash']}.blob"
        blob.write_text("CORRUPTED BYTES", encoding="utf-8")

        with self.assertRaises(GateRequired):
            self.engine.promote(
                gate_token=adj["token"],
                name="PinnedMod",
                description="Frozen bytes module",
                evidence="Verified via cleanroom test suite.",
            )

    def test_expired_token_is_refused(self) -> None:
        adj = self.engine.adjudicate(
            name="ExpiringMod",
            description="Tests TTL refusal",
            evidence="Verified with unit suite.",
        )
        tok = adj["token"]
        tpath = self.engine.gate.verdict_dir / f"{tok}.json"
        body = json.loads(tpath.read_text(encoding="utf-8"))
        body.pop("token", None)
        body["issued_at"] = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat(timespec="seconds")
        new_tok = sha256_bytes(canonical_bytes(body))
        body["token"] = new_tok
        (self.engine.gate.verdict_dir / f"{new_tok}.json").write_text(json.dumps(body), encoding="utf-8")

        with self.assertRaises(GateRequired):
            self.engine.promote(
                gate_token=new_tok,
                name="ExpiringMod",
                description="Tests TTL refusal",
                evidence="Verified with unit suite.",
            )

    def test_revocation_and_superseding_same_name(self) -> None:
        adj1 = self.engine.adjudicate(
            name="CacheLayer",
            description="v1 cache",
            evidence="Verified hit rate in local benchmark.",
        )
        self.engine.gate.revoke_token(adj1["token"], reason="Found race condition")
        with self.assertRaises(GateRequired):
            self.engine.promote(
                gate_token=adj1["token"],
                name="CacheLayer",
                description="v1 cache",
                evidence="Verified hit rate in local benchmark.",
            )

        # Promote v1 cleanly
        adj2 = self.engine.adjudicate(
            name="CacheLayer",
            description="v1 cache fixed",
            evidence="Verified under 8 threads with zero races.",
        )
        self.engine.promote(
            gate_token=adj2["token"],
            name="CacheLayer",
            description="v1 cache fixed",
            evidence="Verified under 8 threads with zero races.",
        )

        # Same name without superseded_use_name must raise IntegrityError
        adj3 = self.engine.adjudicate(
            name="CacheLayer",
            description="v2 cache",
            evidence="Verified 2x speedup on benchmark.",
        )
        with self.assertRaises(IntegrityError):
            self.engine.promote(
                gate_token=adj3["token"],
                name="CacheLayer",
                description="v2 cache",
                evidence="Verified 2x speedup on benchmark.",
            )

        # With superseded_use_name, it promotes M2 and records retirement in §4
        m2 = self.engine.promote(
            gate_token=adj3["token"],
            name="CacheLayer",
            description="v2 cache",
            evidence="Verified 2x speedup on benchmark.",
            superseded_use_name="CacheLayer v1",
        )
        self.assertEqual(m2["id"], "M2")
        retired = self.engine.query(section="retired", mode="recent")
        self.assertEqual(retired["total"], 1)


if __name__ == "__main__":
    unittest.main()
