# Oversee

A workforce screen-monitoring platform: a **.NET 8 Windows desktop agent** that captures
screenshots from company-owned workstations, and a **Django backend** that ingests them and gives
supervisors an audited review surface.

Monitoring here is transparent by construction — the monitored person always knows it is running,
can pause it within a budget, and every supervisor view of a screenshot is itself logged. See
[`specs/constitution.md`](./specs/constitution.md) for the rules that are not negotiable.

> **Status: specification only.** No code yet. The specs below are the deliverable; implementation
> starts at [`tasks.md`](./specs/tasks.md) milestone M0.

---

## This is a spec-driven (SDD) project

The specs are the source of truth. Code follows them, not the other way round.

```
specs/
  constitution.md   Principles that outrank convenience. Read first.
  spec.md           WHAT and WHY  — requirements (FR-*/NFR-*), journeys, acceptance
  design.md         HOW           — architecture, data model, API contract, security
  tasks.md          WHO/WHEN      — milestones M0–M6, task IDs, traceability matrix
```

| Document | Read it when |
|---|---|
| [`constitution.md`](./specs/constitution.md) | Before proposing anything. Nine principles; P1 and P2 are hard limits on what this product may do. |
| [`spec.md`](./specs/spec.md) | You need to know what the system must do. 49 numbered requirements with Given/When/Then acceptance criteria, 13 NFRs, 6 user journeys, and a 10-step POC acceptance scenario. |
| [`design.md`](./specs/design.md) | You need to know how it is built. Stack decisions with rejected alternatives, full data model, the `/api/v1` contract, upload and enrollment sequences, security controls, test strategy, production migration path. |
| [`tasks.md`](./specs/tasks.md) | You are about to write code. ~110 tasks with dependencies, sizes, "done when" conditions, three parallel tracks, critical path, and a requirement→task traceability matrix. |

### The working loop

```
amend spec.md  →  amend design.md  →  add/update tasks.md  →  implement  →  test
```

A PR that changes observable behaviour without a requirement ID is incomplete
([constitution P8](./specs/constitution.md#p8--the-spec-changes-before-the-code-does)).
Reference task IDs in commits: `T-214: assemble and verify upload chunks`.

See [`CONTRIBUTING.md`](./CONTRIBUTING.md) for the branch and commit conventions, the Definition
of Done, and local setup.

---

## Shape of the system

```
Windows workstation                    Server (single host, POC)
┌─────────────────────────┐            ┌────────────────────────────────┐
│ Tray shell (WPF)        │            │ DRF API      /api/v1/agent     │
│ Capture engine (WGC)    │  HTTPS     │              /api/v1/review    │
│ Activity monitor        │ ─────────► │ Django Admin /admin            │
│ SQLite spool (durable)  │  chunked   │ SQLite (WAL) + MEDIA_ROOT      │
│ Chunked uploader        │  resumable │ Scheduler: retention, reaper   │
└─────────────────────────┘            └────────────────────────────────┘
                                                      ▲
                                        React review SPA (timeline, grid, flags)
```

**Target for this release:** single-machine POC — SQLite + local filesystem, no broker, ceiling
of 20 devices. Postgres, S3/MinIO, and Celery are each one named seam away
([`design.md` §12](./specs/design.md#12-production-migration-path)).

## Planned repository layout

```
server/     Django 5.1 + DRF  — apps: org, accounts, devices, ingest, captures, review, audit, retention
web/        React 19 + TS + Vite — supervisor review SPA
client/     .NET 8 — Oversee.Agent (WPF tray), Oversee.Core (pipeline), Oversee.Api (generated), Oversee.Setup (WiX)
specs/      the documents above
docs/       runbook, admin guide, supervisor guide, load + acceptance reports
```

## Before deploying this anywhere real

This software records what people do at work. Three things are the deploying organization's
responsibility, not the software's:

1. **A lawful basis and jurisdiction-appropriate notice.** The product makes monitoring visible
   and bounded; it does not make it lawful.
2. **Writing the disclosure text** that the agent shows before its first capture — a template
   starting point is task [T-613](./specs/tasks.md#m6--packaging-docs-and-acceptance).
3. **Deciding who gets `supervisor` scope**, and accepting that their views are audited too.

The POC is not production-ready and is not represented as such: at-rest encryption of screenshot
blobs and signed audit entries are known, documented gaps
([`design.md` §8](./specs/design.md#8-security-design)).
