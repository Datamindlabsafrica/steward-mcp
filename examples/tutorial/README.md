# Tutorial: an agent that survives its own context

Twenty minutes, no cloud, no API key, no account.

By the end you will have an agent that records a decision, loses its entire context,
and recovers the decision from state. Then you will break the record two ways, and see
exactly which way the chain catches.

## Run it

```bash
git clone https://github.com/Datamindlabsafrica/steward-mcp
cd steward-mcp
python examples/tutorial/demo.py
```

No install step is required: the demo puts `src/` on `PYTHONPATH` itself. Python 3.9+.

## What the demo does

| Step | What happens |
|---|---|
| 1 | `init` creates the ledger and `ANCHOR.md`; one decision is recorded over MCP |
| 2 | `steward_verify` recomputes the hash chain |
| 3 | **the context is wiped**: a brand-new process reads the decision it never saw |
| 4 | the audit trail is tampered with, and `verify` catches it |
| 5 | the *register* text is edited instead, and `verify` does **not** catch it |
| 6 | the last audit entry is deleted, and `verify` does **not** catch that either |

Steps 5 and 6 are not bugs in the demo. They are the current boundary of the mechanism,
and they are printed deliberately. Read [docs/tutorial.md](../../docs/tutorial.md) for
why, and for what closes them.

## Call the tools yourself

`examples/tutorial/mcp_call.py` is a 60-line stdio JSON-RPC client. It speaks the same
protocol an ADE does:

```bash
python examples/tutorial/mcp_call.py status
python examples/tutorial/mcp_call.py decide '{"title":"Price per document","rationale":"Because per-page anchors on commodity cost."}'
python examples/tutorial/mcp_call.py query '{"section":"§8","limit":5}'
python examples/tutorial/mcp_call.py verify
```

State lives in `./.steward/<project>/` unless you set `STEWARD_STATE_DIR` and
`STEWARD_PROJECT`.

## What this proves, and what it does not

Proves: state outlives the process that wrote it; the audit trail detects edits and
altered hashes; recovery needs no memory, only the directory.

Does not prove: that register text is cryptographically bound to the log (it is not
yet, see A6 in v1.1), or that truncation of the chain's tail is detectable without an
external anchor. Both are documented in `docs/tutorial.md` rather than hidden.
