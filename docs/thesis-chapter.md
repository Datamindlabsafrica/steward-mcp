# State Is Not Memory: Why an LLM Agent Needs a Steward

> **Plain-English Summary (for builders):**  
> LLMs do not remember anything—every "memory" feature is either re-reading old chat text (which loses details and contradicts itself) or editing a file with no rules. When you switch models to save money or hit context compaction, your agent quietly forgets what you decided and marks untested work "done."  
> **Steward** fixes that by separating *drafts* from *official truth* (like a Git PR before merge): anyone can write a draft, but marking something verified requires a single-use, tamper-evident gate token tied to real proof. **Reasoning is rented. State is the only thing you own.**
>
> **Dev-to-Paper Glossary:**
> | Paper Term | Plain Developer Meaning |
> | :--- | :--- |
> | *Canonical hallucination* | Your project record itself drifting (forgotten decisions, dropped bugs, fake "verified" claims) |
> | *Semantic write authority* | Rules for who/what is allowed to mark a claim as official project truth |
> | *Two-tier commit* | Drafts (`steward_propose`) vs. merged truth (`steward_promote` behind a gate token) |
> | *State folding* | Summarizing history into only the rules and debt that still apply right now (`ANCHOR.md`) |
> | *Typed registers (§1–§10)* | Separate buckets for Decisions, Open Debt, Verified Components, Focus, and History |
> | *Component ablation (Arm 4)* | Testing the same ledger *without* the gate to prove the gate itself is what prevents drift |

---

*Thesis chapter — ongoing research, v5.3 baseline findings. Design-science account.*

## The claim, stated once

An LLM is a stateless function. Every "memory" it appears to have is either a re-read
of something (the context window, a retrieval hit, a vendor-side recall feature) or a
write that nothing protects. This chapter argues that agent architecture is missing authority over state: typed writes, audited provenance, and a gate that fails closed. Stated narrowly, as a falsifiable claim:

> **Gate-enforced semantic commitments prevent canonical hallucination under
> adversarial writes, model swaps, and contradictions.**

"Canonical hallucination" is worth defining before we go on. The usual kind is the model confabulating a fact in a chat reply. This kind is the agent's *own record of truth* drifting: a decision logged that was never ratified, a
constraint that quietly disappears between sessions, a mechanism marked "validated"
on evidence nobody can find. The model can be swapped or re-prompted; the damage
happens when the state lies.

## The landscape: everything stateless, everyone pretending otherwise

Start with the mechanics, because the marketing obscures them.

You call a model. It returns text. If you call it again, it remembers nothing. The
weights are frozen and the session is gone. Everything that makes an agent *seem* to
have a continuous life is bolted on around that void, and the bolt-ons fall into two
families.

The first family is **recall**: re-read the past at inference time. Context windows,
RAG over old transcripts, vendor "memory" features, recursive summaries of summaries.
All of these answer one question, *what did we say before?*, by retrieval. Retrieval is probabilistic and lossy. Nothing about a retrieved text makes it true. If the transcript says the deadline is Friday
and the summary says Thursday, the model will pick whichever is nearer to its
attention on the day you ask.

The second family is **commitment**: write the present into a durable record with
rules about how it may change. This is what databases, ledgers, and version control
do for human institutions, and it is almost entirely absent from agent stacks. What
exists instead is prompt stuffing (put the whole past in the window and hope), or
"memory files" that anything with write access may quietly rewrite.

The distinction we keep coming back to is between rented reasoning and owned state. The reasoning is rented: you pay per token, the model can change under you,
the provider can retrain, and the intelligence disappears when the invoice does. The
state is the only thing you can own outright. The engineering question changes shape with that: what do we write down, under what rules, and who is allowed to change it?

## How this started, honestly

This was not a research program. It began as a mess.

We run long, multi-persona working sessions, different reasoning lenses on the same
problems, over months. The context filled up. Important things (decisions, debts,
mechanisms that actually worked) were getting evicted, summarized into mush, or
restated wrongly in the next session. The failure mode was personal and daily: *the
system forgot what we had decided, and worse, misremembered it.*

We wrote a prompt. A "steward" prompt: here is the state, guard it, tell us what
changed. That worked for about a week. The prompt was doing enforcement with words,
and words are exactly the substrate that a stateless model discards. The steward
prompt itself needed a steward.

That is the moment this became an engineering problem. If the constraints are going
to survive contact with a stochastic function, they cannot live in the instructions.
They have to live outside the model, in a program that the model must go through.
The prompt-level steward became a steward *engine*: a small state machine with typed
registers and an audit chain, and a thin client the agent uses to talk to it.

## What the engine is

The engine is boring in the way good infrastructure is boring. It is a file-backed
state store (the state is a single JSON file, deliberately separated from the code)
with three properties doing the real work.

Typed registers. State is not one blob; it is partitioned by *kind*. Substrate
facts, validated mechanisms, open inquiries, deprecations, risks, module records,
carried debt, ratified decisions, conventions, and an intent audit. Ten registers,
but the panel review of this architecture kept pulling us back to the deeper design:
those ten are really four state primitives (commitments, liabilities, working context, and history) rendered as domain views. The taxonomy is presentation; the
primitives are the contract.

An append-only history. Every write appends a hash-chained audit entry. We will be honest about what that buys and what it does not, but the operational
value is immediate: you can replay the state's history, and you can see *how* the
present record came to be.

Two-tier commit. This fell out of the panel review and out of scar tissue. Work
produces claims constantly; most of them are speculative. The engine separates proposal from canonical. Anything may be written as a proposal: cheap, undoable, clearly marked as unvalidated. Promotion to canonical requires an evidence-bound token, a single-use tamper-evident grant tied to the content hash of what it promotes. The mechanism exists *before* the write (fail closed), and each promotion carries a basis (inherited, admitted, or explicitly bypassed) so a reader
can always ask "why is this canonical?" and get an answer. The panel's sharpest
finding was that the publishable contribution is exactly here: semantic write authority with provenance about proposal-vs-ratified, not the hash chain.

One more piece deserves naming because it answers the "why not just retrieve?"
question: state folding. A state engine does not replace retrieval; it decides
what has *earned* the right to be in front of the model as truth. Retrieval answers
"what did we say?" Folding answers "what is currently binding?", and only the second one is allowed to constrain the agent's behaviour.

The registers are best read as an **ontology** of project truth, with one addition that ontologies do not have: order. An ontology says what kinds of thing may exist (a decision, a debt, a mechanism, a risk). The ledger says which of them are the case here, and in what sequence they became so. Ontology without order is a dictionary; order without ontology is noise. Neither one alone is a record.

## The gate, and what the hash chain is not

An audit chain is a deterrent, not a defence. We said it first, so nobody has to say
it for us: anyone who can rewrite the state can rewrite the chain, the same lesson
everyone re-learns with Git. The chain's value is forensic: it preserves evidence of
what happened and makes silent edits visible.

The defence is the gate. Canonical writes require an authority that is easy to revoke
and hard to forge: tokens are single-use, expire, and are bound to the exact content
they promote. Adversarial means three concrete things here, and each one names a
failure the gate closes:

- Adversarial writes: a model in a confused or prompted state tries to write
  directly into canonical state. It cannot; the write is refused at the boundary, not
  debated in the prompt.
- Model swaps: we change models constantly (ours is a multi-model practice). With
  recall-only memory, a swap silently changes what the "system" believes. With gated
  commitments, the model can behave differently, but it cannot *redefine* what is
  decided. State is model-independent by construction.
- Contradictions: new work collides with old commitments. Instead of the last
  writer winning quietly, the contradiction surfaces as a visible event: the new claim
  lands as a proposal or an admitted write with its basis recorded, and the conflict
  against existing canonical entries is readable in the audit.

## Where the evidence stands

The evidence is one deployment under months of daily hard use: 123 promoted mechanisms, 190 logged decisions,
43 audit-intent records, 258 hash-chained audit entries. This is an N=1 design-science case and we will not dress it as a benchmark: it shows the design
works when it is used hard, not that it beats alternatives on a leaderboard. The
honest claim is an existence proof (*there exists a working configuration in which
canonical hallucination did not occur across hundreds of state mutations*), and the
audit log is the dataset that makes that checkable rather than anecdotal.

The architecture also passes the test we set for publishing any idea like this: a stranger can rebuild it without us. The proof is now a public artifact, a clean-room release of engine, client, and gate companion, PII-scrubbed, hash-manifested, and verified to run on a machine that has never seen our paths. The live ecosystem stays
private; the versioned baseline is the reproducible anchor this chapter cites.

## How to prove this wrong

A claim that cannot lose is not a claim. Here is the falsifier, including the
confound in our first version of it.

The test takes real historical decision points from the audit log, roughly 25
turns where the work demanded a durable constraint. Replay each one under four arms,
at equal token cost:

1. full steward (gated engine + client),
2. RAG over old transcripts,
3. recursive summary memory,
4. the ungated steward, the same engine with the gate open.

Measure constraint-violation rate per replay: did the system contradict a binding
decision, drop it, or invent a decision never made?

The confound and the fix. Comparing the full steward to RAG alone cannot tell you *why* it wins, because it bundles the register schema, the audit chain, the folding, and
the gate into one arm. The ablation that makes the claim falsifiable is arm 4: if the
ungated engine performs as well as the gated one, then the gate is not the mechanism
and this chapter is wrong about what matters. If it fails where the gated arm succeeds specifically under adversarial writes and model swaps, the gate earns its place causally, not rhetorically. The panel also agreed we cannot just "run the
project three ways": the confounded comparison is exactly what the component
ablations are for.

What would falsify the thesis outright: ungated ≈ gated on
violations; violations occurring in the gated arm at rates no better than recall
baselines; or an operational cost so high that people route around the gate in practice.

## What follows if this is true

If gate-enforced commitments are what hold an agent's truth, then the industry's
memory products are solving the wrong problem: they make recall better while leaving
the write path ungoverned. The scarce asset in agent architecture is semantic write authority: who may change what is considered true and under what evidence.

For the environments we build for (edge deployments, air-gapped boxes, operators on
the ground), this is not an abstraction. Sovereign AI that forgets its constraints is
a liability in a clinic, a court, or a co-op's books. The steward is one answer: cheap, local, inspectable, and it keeps the state it is given. Reasoning stays rented. What we decide stays ours, so long as something holds the boundary.

---

*Notes for the citation pass: claims about recall vs commitment draw on the standard
stateless-inference account of transformer APIs; the two-tier commit and
evidence-bound token design parallels Design by Contract (Meyer, 1988) and
capability-based security; the hash-chain honesty concession follows the well-known
"git is not tamper-proof" argument in version-control forensics. Citations are format-plausible, not verified. Run them through a citation check before submission.*
