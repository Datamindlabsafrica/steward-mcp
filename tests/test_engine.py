"""Tests for StewardEngine: typed registers, locking, concurrency, path guards, and hash-chain verification."""

from __future__ import annotations

import concurrent.futures
import json
import tempfile
import unittest
from pathlib import Path

from steward_mcp.engine import IntegrityError, StewardEngine, validate_project_id
from steward_mcp.handoff import freeze_anchor, restore_anchor


class TestStewardEngine(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._tmp.name) / ".steward"
        self.engine = StewardEngine(state_dir=self.state_dir, project_id="demo_app")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_project_id_refuses_traversal(self) -> None:
        for bad in ["../evil", "../../etc", "a/b", "a\\b", ".hidden", "", "   ", "bad name!"]:
            with self.assertRaises(IntegrityError):
                validate_project_id(bad)

    def test_decisions_debt_focus_and_queries(self) -> None:
        dec = self.engine.record_decision(
            title="Use SQLite WAL mode",
            rationale="Offline-first local durability with zero daemon overhead.",
            tags=["storage", "offline"],
        )
        self.assertEqual(dec["id"], "DEC-0001")

        debt = self.engine.record_debt(
            debt_id="DEBT-RETRY",
            description="Webhook sender lacks exponential backoff on HTTP 503.",
            blocker="Needs queue table",
        )
        self.assertEqual(debt["status"], "OPEN")

        with self.assertRaises(IntegrityError):
            self.engine.record_debt(debt_id="DEBT-RETRY", description="Duplicate ID should fail.")

        resolved = self.engine.resolve_debt(
            debt_id="DEBT-RETRY",
            resolution_note="Added bounded backoff with 5 retries; verified in test_retry.py.",
        )
        self.assertEqual(resolved["status"], "RESOLVED")
        self.assertIsNotNone(resolved["resolved_at"])

        focus = self.engine.set_focus(
            presenting_challenge="Ship v1 MCP",
            hypothesis="Zero-dep stdio lowers ADE onboarding friction.",
            success_condition="All tests pass in cleanroom.",
            next_action="Run test suite",
        )
        self.assertEqual(focus["status"], "ACTIVE")

        st = self.engine.status()
        self.assertEqual(st["counts"]["decisions"], 1)
        self.assertEqual(st["counts"]["open_debt"], 0)
        self.assertEqual(st["counts"]["total_debt"], 1)

        q_search = self.engine.query(section="decisions", mode="search", search_term="sqlite")
        self.assertEqual(q_search["total_matches"], 1)

        q_entry = self.engine.query(section="§8", mode="entry", key_or_id="DEC-0001")
        self.assertTrue(q_entry["found"])
        self.assertEqual(q_entry["entry"]["title"], "Use SQLite WAL mode")

    def test_freeze_and_restore_anchor(self) -> None:
        self.engine.record_decision(title="Keep it local", rationale="No cloud dependencies in v1.")
        self.engine.record_debt(debt_id="DEBT-1", description="Need Windows CI smoke test.")
        frozen = freeze_anchor(self.engine)
        self.assertTrue(Path(frozen["anchor_path"]).is_file())
        self.assertIn("Keep it local", frozen["markdown"])
        self.assertIn("DEBT-1", frozen["markdown"])

        restored = restore_anchor(self.engine)
        self.assertIn("Steward Anchor", restored["markdown"])
        self.assertEqual(restored["status"]["counts"]["decisions"], 1)

    def test_audit_chain_detects_tampering(self) -> None:
        self.engine.record_decision(title="Decision One", rationale="First binding decision.")
        self.engine.record_decision(title="Decision Two", rationale="Second binding decision.")
        self.assertTrue(self.engine.verify()["ok"])

        # Tamper with an audit entry on disk
        raw = json.loads(self.engine.state_path.read_text(encoding="utf-8"))
        raw["audit_log"][1]["details"]["title"] = "TAMPERED"
        self.engine.state_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

        report = self.engine.verify()
        self.assertFalse(report["ok"])
        self.assertTrue(any("hash mismatch" in err.lower() for err in report["errors"]))

    def test_concurrent_writes_preserve_all_decisions_and_chain(self) -> None:
        def worker(i: int) -> str:
            eng = StewardEngine(state_dir=self.state_dir, project_id="demo_app")
            d = eng.record_decision(title=f"Decision {i}", rationale=f"Concurrent rationale #{i}")
            return d["id"]

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(worker, range(24)))

        self.assertEqual(len(set(ids)), 24)
        st = self.engine.status()
        self.assertEqual(st["counts"]["decisions"], 24)
        ver = self.engine.verify()
        self.assertTrue(ver["ok"], f"Audit chain broken under concurrency: {ver['errors']}")

    def test_readers_tolerate_malformed_neighbour_entries(self) -> None:
        self.engine.record_decision(title="Normal Decision", rationale="Standard entry shape.")
        # Simulate a legacy or foreign key/value entry inside §8, §7, §2 lacking 'id'/'title'
        raw = json.loads(self.engine.state_path.read_text(encoding="utf-8"))
        raw["registers"]["§8"]["entries"].append({"key": "legacy_substrate_obj", "value": {"a": 1}})
        raw["registers"]["§7"]["entries"].append({"status": "OPEN", "key": "legacy_debt_obj"})
        raw["registers"]["§2"]["entries"].append({"key": "legacy_mech_obj"})
        self.engine.state_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

        st = self.engine.status()
        self.assertEqual(st["counts"]["decisions"], 2)
        self.assertEqual(st["recent_decisions"][-1]["id"], "legacy_substrate_obj")
        self.assertIn("legacy_debt_obj", st["open_debt_ids"])

        q = self.engine.query(section="decisions", mode="recent", limit=5)
        self.assertEqual(q["total"], 2)

        restored = restore_anchor(self.engine)
        self.assertIn("legacy_substrate_obj", restored["markdown"])
        self.assertIn("legacy_debt_obj", restored["markdown"])
        self.assertIn("legacy_mech_obj", restored["markdown"])


if __name__ == "__main__":
    unittest.main()
