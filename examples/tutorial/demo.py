"""The 20-minute path, executed. Run from the repo root:

    python examples/tutorial/demo.py

Every line printed here comes from a real run. Nothing is mocked, and the last three
steps deliberately show the boundary of what the chain covers, because a tutorial
that only shows the happy path is advertising, not engineering.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_call import Client, REPO  # noqa: E402


def rule(title):
    print("\n" + "=" * 68)
    print(title)
    print("=" * 68)


def fresh():
    """A clean ledger with one decision in it. Each tamper case gets its own."""
    state = tempfile.mkdtemp(prefix="steward-tutorial-")
    env = {**os.environ, "PYTHONPATH": os.path.join(REPO, "src"),
           "STEWARD_STATE_DIR": state, "STEWARD_PROJECT": "tutorial"}
    subprocess.run([sys.executable, "-m", "steward_mcp", "--state-dir", state,
                    "--project", "tutorial", "init"], capture_output=True, text=True, env=env)
    c = Client(state, "tutorial")
    c.call("steward_decide", {
        "title": "Price per document, never per page",
        "rationale": "Per-page pricing anchors the buyer on OCR commodity cost; per-document pricing anchors on the value of the answer.",
    })
    c.close()
    return state


def lp(state):
    return os.path.join(state, "tutorial", "active_state.json")


def load(p):
    with open(p) as f:
        return json.load(f)


def save(p, d):
    with open(p, "w") as f:
        json.dump(d, f)


def verify(state) -> dict:
    c = Client(state, "tutorial")
    try:
        return c.call("steward_verify", {})
    finally:
        c.close()


# ---------------------------------------------------------------- 1 to 5
state = fresh()

rule("STEP 1  init + record one decision  (the agent writes to state)")
d = load(lp(state))
print("  state dir:", os.path.join(state, "tutorial"))
print("  files:", ", ".join(sorted(os.listdir(os.path.join(state, "tutorial")))))
print("  decision:", d["registers"]["§8"]["entries"][0]["title"])
print("  audit entries:", len(d["audit_log"]), "| last action:", d["audit_log"][-1]["action"])
print("  last hash:", d["audit_log"][-1]["hash"][:32], "...")

rule("STEP 2  verify the chain")
print(json.dumps(verify(state), indent=2))

rule("STEP 3  wipe the context  (a brand-new process with zero memory)")
c = Client(state, "tutorial")  # fresh subprocess: has never seen the decision above
st = c.call("steward_status", {})
print("  decisions this cold agent can see:", st["counts"]["decisions"])
q = c.call("steward_query", {"section": "§8", "limit": 3})
print("  recovered from state:", json.dumps(q["entries"][0]["title"]))
print("  rationale intact:", q["entries"][0]["rationale"][:58], "...")
c.close()

# ---------------------------------------------------------------- 6
rule("STEP 4  tamper the AUDIT TRAIL  (this is what verify catches)")
s = fresh()
d = load(lp(s)); d["audit_log"][-1]["details"]["title"] = "TAMPERED"; save(lp(s), d)
print(json.dumps(verify(s), indent=2))
shutil.rmtree(s, ignore_errors=True)

# ---------------------------------------------------------------- 7a
rule("STEP 5  HONEST LIMIT A: edit the REGISTER text, leave the log alone")
s = fresh()
d = load(lp(s))
d["registers"]["§8"]["entries"][0]["rationale"] = "TAMPERED rationale that was never recorded"
save(lp(s), d)
print(json.dumps(verify(s), indent=2))
print("\n  ^ ok=true. Register entries are not yet cryptographically bound to the audit")
print("    log, so a rationale can be rewritten without the chain noticing.")
print("    Content binding (two-hash / A6) is scheduled for v1.1 per DEC-0018.")
shutil.rmtree(s, ignore_errors=True)

# ---------------------------------------------------------------- 7b
rule("STEP 6  HONEST LIMIT B: delete the last audit entry")
s = fresh()
d = load(lp(s)); d["audit_log"].pop(); save(lp(s), d)
print(json.dumps(verify(s), indent=2))
print("\n  ^ ok=true with 2 entries checked. A chain with no external head anchor")
print("    cannot detect truncation of its own tail. Pin the head hash (commit")
print("    ANCHOR.md, or store the head outside the ledger) to close this.")
shutil.rmtree(s, ignore_errors=True)

# ---------------------------------------------------------------- 8
rule("STEP 7  do it yourself")
print("  python examples/tutorial/mcp_call.py status")
print("  python examples/tutorial/mcp_call.py decide '{\"title\":\"...\",\"rationale\":\"...\"}'")
print("  python examples/tutorial/mcp_call.py verify")
