"""Establish exactly what steward_verify covers. Three cases, real output."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, "examples/tutorial")
from mcp_call import Client

def fresh():
    s = tempfile.mkdtemp(prefix="steward-scope-")
    os.environ["STEWARD_STATE_DIR"] = s
    os.environ["STEWARD_PROJECT"] = "t"
    subprocess.run([sys.executable, "-m", "steward_mcp", "--state-dir", s, "--project", "t", "init"],
                   capture_output=True, text=True, env={**os.environ, "PYTHONPATH": "src"})
    c = Client(s, "t")
    c.call("steward_decide", {"title": "Alpha decision", "rationale": "because reasons"})
    c.close()
    return s, os.path.join(s, "t", "active_state.json")

def verify(s):
    c = Client(s, "t")
    r = c.call("steward_verify", {})
    c.close()
    return r

def load(p): return json.load(open(p))
def save(p, d): json.dump(d, open(p, "w"))

# Case A: edit register text only
s, p = fresh()
d = load(p); d["registers"]["§8"]["entries"][0]["rationale"] = "TAMPERED rationale"
save(p, d)
print("A register-text-only  ->", json.dumps(verify(s)))

# Case B: edit audit details
s, p = fresh()
d = load(p); d["audit_log"][-1]["details"]["title"] = "TAMPERED"
save(p, d)
print("B audit-details       ->", json.dumps(verify(s)))

# Case C: edit audit hash
s, p = fresh()
d = load(p); d["audit_log"][-1]["hash"] = "0" * 64
save(p, d)
print("C audit-hash          ->", json.dumps(verify(s)))

# Case D: delete an audit entry
s, p = fresh()
d = load(p); d["audit_log"].pop()
save(p, d)
print("D audit-entry-removed ->", json.dumps(verify(s)))
