"""Minimal stdio JSON-RPC client for steward-mcp. Used by the tutorial and demos.

    python examples/tutorial/mcp_call.py status
    python examples/tutorial/mcp_call.py decide '{"title":"...","rationale":"..."}'
"""
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATE = os.environ.get("STEWARD_STATE_DIR", os.path.join(REPO, ".steward"))
PROJECT = os.environ.get("STEWARD_PROJECT", "tutorial")


class Client:
    def __init__(self, state_dir=None, project=None):
        env = dict(os.environ)
        env["PYTHONPATH"] = os.path.join(REPO, "src")
        env["STEWARD_STATE_DIR"] = state_dir or STATE
        env["STEWARD_PROJECT"] = project or PROJECT
        self.p = subprocess.Popen(
            [sys.executable, "-m", "steward_mcp", "serve"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env, cwd=REPO,
        )
        self._id = 0
        assert self.p.stdin and self.p.stdout and self.p.stderr
        self.request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "tutorial-client", "version": "1.0"},
        })

    def request(self, method, params=None):
        self._id += 1
        msg = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        if not line:
            err = self.p.stderr.read()
            raise RuntimeError(f"server closed the stream: {err[:400]}")
        return json.loads(line)

    def call(self, tool: str, arguments=None) -> dict:
        resp = self.request("tools/call", {"name": tool, "arguments": arguments or {}})
        if "error" in resp:
            return {"error": resp["error"]}
        content = resp.get("result", {}).get("content", [])
        text = content[0].get("text", "") if content else ""
        try:
            return json.loads(text)
        except Exception:
            return {"text": text}

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=5)
        except Exception:
            self.p.kill()


if __name__ == "__main__":
    tool = sys.argv[1] if len(sys.argv) > 1 else "status"
    args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    c = Client()
    try:
        print(json.dumps(c.call("steward_" + tool, args), indent=2, ensure_ascii=False))
    finally:
        c.close()
