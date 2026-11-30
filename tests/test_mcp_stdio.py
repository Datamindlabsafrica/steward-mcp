"""End-to-end MCP stdio JSON-RPC integration test spawning `python3 -m steward_mcp serve`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")


class TestMCPStdio(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state_dir = self.root / ".steward"
        env = dict(os.environ)
        env["PYTHONPATH"] = SRC_DIR
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "steward_mcp", "serve", "--state-dir", str(self.state_dir), "--project", "e2e"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self._req_id = 0

    def tearDown(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        if self.proc.stdout:
            self.proc.stdout.close()
        if self.proc.stderr:
            self.proc.stderr.close()
        self.proc.wait(timeout=5)
        self._tmp.cleanup()

    def rpc(self, method: str, params: dict | None = None) -> dict:
        self._req_id += 1
        payload = {"jsonrpc": "2.0", "id": self._req_id, "method": method, "params": params or {}}
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        self.assertTrue(line, "Server closed stdout unexpectedly")
        return json.loads(line)

    def call_tool(self, name: str, arguments: dict | None = None) -> tuple[bool, dict | str]:
        resp = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        self.assertIn("result", resp, resp)
        res = resp["result"]
        is_err = bool(res.get("isError", False))
        text = res["content"][0]["text"]
        if not is_err:
            return False, json.loads(text)
        return True, text

    def test_full_mcp_lifecycle(self) -> None:
        init = self.rpc("initialize", {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test", "version": "1"}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "steward-mcp")

        tools = self.rpc("tools/list")["result"]["tools"]
        tool_names = {t["name"] for t in tools}
        self.assertEqual(len(tool_names), 12)
        self.assertIn("steward_adjudicate", tool_names)

        # Decide, open/resolve debt, set focus
        err, dec = self.call_tool("steward_decide", {"title": "Zero external deps", "rationale": "Runs anywhere Python 3.10+ exists."})
        self.assertFalse(err)
        self.assertEqual(dec["id"], "DEC-0001")

        err, _ = self.call_tool("steward_debt_open", {"debt_id": "DEBT-DOC", "description": "Add Windows guide."})
        self.assertFalse(err)

        # Two-tier commit via MCP
        err, prop = self.call_tool(
            "steward_propose",
            {"name": "Stdio Router", "description": "Dispatches MCP JSON-RPC calls.", "evidence": "Verified via live stdio subprocess roundtrip."},
        )
        self.assertFalse(err)
        self.assertEqual(prop["id"], "PROP-0001")

        # Attempting promote without a valid token returns isError=True (fail-closed)
        err, msg = self.call_tool("steward_promote", {"gate_token": "0" * 64, "proposal_id": "PROP-0001"})
        self.assertTrue(err)
        self.assertIn("GateRequired", msg)

        # Adjudicate then promote
        err, adj = self.call_tool("steward_adjudicate", {"proposal_id": "PROP-0001"})
        self.assertFalse(err)
        self.assertEqual(adj["verdict"], "ALLOW")

        err, promoted = self.call_tool("steward_promote", {"gate_token": adj["token"], "proposal_id": "PROP-0001"})
        self.assertFalse(err)
        self.assertEqual(promoted["id"], "M1")

        # Freeze, restore, verify
        err, frozen = self.call_tool("steward_freeze")
        self.assertFalse(err)
        self.assertIn("Zero external deps", frozen["markdown"])

        err, verified = self.call_tool("steward_verify")
        self.assertFalse(err)
        self.assertTrue(verified["ok"])

        # Resources & prompts
        res_list = self.rpc("resources/list")["result"]["resources"]
        self.assertEqual({r["uri"] for r in res_list}, {"steward://status", "steward://anchor", "steward://debt/open"})

        anchor_res = self.rpc("resources/read", {"uri": "steward://anchor"})["result"]["contents"][0]["text"]
        self.assertIn("Stdio Router", anchor_res)

        prompts = self.rpc("prompts/list")["result"]["prompts"]
        self.assertEqual({p["name"] for p in prompts}, {"onboard", "handoff"})

        onboard = self.rpc("prompts/get", {"name": "onboard"})["result"]
        self.assertIn("Zero external deps", onboard["messages"][0]["content"]["text"])


if __name__ == "__main__":
    unittest.main()
