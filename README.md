# Oversee

A workforce screen-monitoring platform: a **.NET 10 Windows desktop agent** that captures
screenshots from company-owned workstations, and a **Django backend** that ingests them and gives
supervisors an audited review surface.

Monitoring here is transparent by construction — the monitored person always knows it is running,
can pause it within a budget, and every supervisor view of a screenshot is itself logged. See
[`specs/constitution.md`](./specs/constitution.md) for the rules that are not negotiable.

> **Status: the agent works end to end.** A workstation enrols, shows its notice, records
> consent, and its screenshots arrive on the server under the right device. What is missing is
> the half a supervisor uses: there is no page that shows a screenshot yet. That is the next
> four steps, listed in [`plan.md`](./specs/plan.md), which is also where every deliberate
> departure from the specifications below is recorded.

---

## This is a spec-driven (SDD) project

The specs are the source of truth. Code follows them, not the other way round.

```
specs/
  constitution.md   Principles that outrank convenience. Read first.
  spec.md           WHAT and WHY  — requirements (FR-*/NFR-*), journeys, acceptance
  design.md         HOW           — architecture, data model, API contract, security
  tasks.md          WHO/WHEN      — the original milestones and task IDs
  plan.md           WHAT IS BEING BUILT — the V1 subset, every amendment to
                    the documents above, and the step ledger
```

Read `plan.md` alongside any of the others. The four older documents describe a larger product
than the one being built, and §2 of the plan records each place the two deliberately differ — so
a difference reads as a decision rather than as drift.

| Document | Read it when |
|---|---|
| [`constitution.md`](./specs/constitution.md) | Before proposing anything. Nine principles; P1 and P2 are hard limits on what this product may do. |
| [`spec.md`](./specs/spec.md) | You need to know what the system must do. 49 numbered requirements with Given/When/Then acceptance criteria, 13 NFRs, 6 user journeys, and a 10-step POC acceptance scenario. |
| [`design.md`](./specs/design.md) | You need to know how it is built. Stack decisions with rejected alternatives, full data model, the `/api/v1` contract, upload and enrollment sequences, security controls, test strategy, production migration path. |
| [`tasks.md`](./specs/tasks.md) | You want the original breakdown. ~110 tasks with dependencies, sizes, "done when" conditions and a requirement→task traceability matrix. Written before the scope was cut; `plan.md` is what is actually being built. |
| [`plan.md`](./specs/plan.md) | You are about to write code. The V1 subset step by step, what each step verified, and every amendment to the four documents above. |

### The working loop

```
decide in plan.md  →  implement with its tests  →  verify  →  one commit
```

A change to observable behaviour that is not written down somewhere is incomplete
([constitution P8](./specs/constitution.md#p8--the-spec-changes-before-the-code-does)). In
practice that means `plan.md`: a step records what it set out to do and what verifying it
actually showed, including the times those two differed.

See [`CONTRIBUTING.md`](./CONTRIBUTING.md) for the branch and commit conventions, the Definition
of Done, and local setup.

---

## Shape of the system

```
Windows workstation                    Server (one host on the LAN)
┌─────────────────────────┐            ┌────────────────────────────────┐
│ Tray shell (WPF)        │            │ DRF API      /api/v1/agent     │
│ Capture engine (BitBlt) │  HTTPS     │ Django Admin /admin            │
│ Activity monitor        │ ─────────► │ SQLite (WAL) + MEDIA_ROOT      │
│ SQLite spool (durable)  │            │ Review pages (Django templates)│
│ Uploader, oldest first  │            │ Retention, run on a schedule   │
└─────────────────────────┘            └────────────────────────────────┘
```

The uploader sends each capture whole rather than in resumable chunks: a screenshot is about
250 KB on an office network, and retrying one is cheaper to build and to reason about than
resuming it. The review pages are Django templates, not a separate frontend — one reviewer does
not justify a second build system.

**Target for this release:** one administrator, five to ten Windows workstations, on a local
network. SQLite and the local filesystem, with no broker and no object store. Those were once
described here as proof-of-concept shortcuts; at this size they are the answer, and the decision
is recorded in [`plan.md` §2.4](./specs/plan.md). The seams to replace them are still in place
if a second organization ever shares a server.

## Repository layout

```
server/     Django 5.2 + DRF — apps: org, accounts, devices, captures, activity, audit, common
client/     .NET 10 — Oversee.Agent (WPF tray), Oversee.Core (capture, spool, upload)
specs/      the documents above
```

The agent and the server speak plain JSON and multipart over HTTPS. There was an OpenAPI schema
and a generated C# client; both were removed, and `specs/plan.md` C4 says why.

## Before deploying this anywhere real

This software records what people do at work. Three things are the deploying organization's
responsibility, not the software's:

1. **A lawful basis and jurisdiction-appropriate notice.** The product makes monitoring visible
   and bounded; it does not make it lawful.
2. **Writing the disclosure text** that the agent shows before its first capture. It is a field
   on the capture policy, and the agent shows exactly what is in it, word for word.
3. **Deciding who gets `supervisor` scope**, and accepting that their views are audited too.

This is not production-ready and is not represented as such: at-rest encryption of screenshot
blobs and signed audit entries are known, documented gaps
([`design.md` §8](./specs/design.md#8-security-design)).
