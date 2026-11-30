# Tutorial: an agent that survives its own context

Twenty minutes. No cloud, no API key, no account. Python 3.9+.

Every output block below is a real run of `examples/tutorial/demo.py`, captured verbatim.
Where the mechanism has a limit, the limit is shown rather than described.

---

## 1. Clone and run

```bash
git clone https://github.com/Datamindlabsafrica/steward-mcp
cd steward-mcp
python examples/tutorial/demo.py
```

The demo sets `PYTHONPATH=src` itself, so there is no install step. If you prefer a
normal install:

```bash
pip install -e .
steward-mcp --help
```

---

## 2. What the state looks like after one decision

```
STEP 1  init + record one decision  (the agent writes to state)
====================================================================
  state dir: .../steward-tutorial-.../tutorial
  files: ANCHOR.md, active_state.json, active_state.lock
  decision: Price per document, never per page
  audit entries: 3 | last action: RECORD_DECISION
  last hash: 515df2aaf6f501230e8a0b8e70c39352 ...
```

Three files, in a directory you own:

- `active_state.json` — the registers and the audit log
- `ANCHOR.md` — a human-readable snapshot for a cold reader
- `active_state.lock` — the reentrant lock that serialises writers

Nothing is sent anywhere. There is no account and no telemetry.

---

## 3. Verify the chain

```
STEP 2  verify the chain
====================================================================
{
  "ok": true,
  "project_id": "tutorial",
  "audit_entries_checked": 3,
  "canonical_mechanisms_checked": 0,
  "gate_tokens_verified": 0,
  "errors": []
}
```

`verify` recomputes each entry's hash from its fields and its predecessor's hash, so a
single edited field or a re-pointed link shows up as a mismatch.

---

## 4. The point: wipe the context

This is the step the whole thing exists for. A brand-new process is started. It has
never seen the decision, the rationale, or the earlier conversation. All it has is the
directory.

```
STEP 3  wipe the context  (a brand-new process with zero memory)
====================================================================
  decisions this cold agent can see: 1
  recovered from state: "Price per document, never per page"
  rationale intact: Per-page pricing anchors the buyer on OCR commodity cost;  ...
```

That is the difference between memory and state. The model's memory ended with the
process. The record did not.

---

## 5. What `verify` catches

Edit one field of the audit trail and verify again:

```
STEP 4  tamper the AUDIT TRAIL  (this is what verify catches)
====================================================================
{
  "ok": false,
  "audit_entries_checked": 3,
  "errors": ["Audit hash mismatch at index 3: tampered or corrupted entry."]
}
```

Good. That is the property the chain was built for: the trail cannot be quietly edited.

---

## 6. What `verify` does **not** catch (yet)

### 6a. Register text

Same ledger, but edit the decision's *rationale* in the register and leave the audit
log alone:

```
STEP 5  HONEST LIMIT A: edit the REGISTER text, leave the log alone
====================================================================
{
  "ok": true,
  "audit_entries_checked": 3,
  "errors": []
}
```

`ok=true`. The rationale can be rewritten and the chain will not notice, because register
entries are **not yet cryptographically bound to the audit log**. The audit entry stores
`{id, title, cycle}`, not a hash of the whole entry.

### 6b. Tail truncation

Delete the last audit entry:

```
STEP 6  HONEST LIMIT B: delete the last audit entry
====================================================================
{
  "ok": true,
  "audit_entries_checked": 2,
  "errors": []
}
```

`ok=true` with two entries checked. A hash chain proves internal consistency and order,
but with no external anchor it cannot prove that the tail is the real tail. An attacker
who deletes the most recent action leaves a shorter chain that still verifies.

### 6c. Why these are documented instead of hidden

A tool whose purpose is verifiable state must not overclaim its own verification. The
two gaps are known, bounded and scheduled:

- **Content binding (two-hash / A6)** lands in v1.1. Each register entry gets its own
  content hash, and that hash is recorded in the audit entry, so the log commits to the
  register and a rewritten rationale breaks verification.
- **Head anchoring** closes 6b: store the head hash outside the ledger. The cheapest
  version is committing `ANCHOR.md` to git after each cycle, which makes truncation
  visible as a mismatch against the last published head.

Until both land, the accurate claim is: *ordered, hash-chained audit trail, tamper-evident
for edits and altered hashes; register-to-log binding and head anchoring in v1.1.*

---

## 7. Call the tools yourself

`examples/tutorial/mcp_call.py` is a small stdio JSON-RPC client, the same protocol an
ADE speaks:

```bash
python examples/tutorial/mcp_call.py status
python examples/tutorial/mcp_call.py decide '{"title":"Price per document","rationale":"Because per-page anchors on commodity cost."}'
python examples/tutorial/mcp_call.py query '{"section":"§8","limit":5}'
python examples/tutorial/mcp_call.py verify
```

If your shell mangles the quoting, pass the JSON in a file or on stdin instead, which is
identical to the above and safe in any shell:

```bash
printf '{"title":"Price per document","rationale":"Short reason."}' > args.json
python examples/tutorial/mcp_call.py decide @args.json
echo '{"section":"§8","limit":5}' | python examples/tutorial/mcp_call.py query -
```

Bad arguments print a usage line and exit 2 rather than raising a traceback.

Available tools: `steward_status`, `steward_query`, `steward_decide`, `steward_debt_open`,
`steward_debt_resolve`, `steward_focus`, `steward_propose`, `steward_adjudicate`,
`steward_promote`, `steward_freeze`, `steward_restore`, `steward_verify`.

---

## 8. Next

- Point your ADE at the server and drop the matching rule file from `ade-rules/` in.
- Set `STEWARD_STATE_DIR` to keep one ledger across projects, or leave it per-repo.
- Commit `.steward/` to git so the head is anchored by your normal workflow.
