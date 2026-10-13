# Oversee — Project Constitution

| | |
|---|---|
| **Document** | `specs/constitution.md` (the rules that outrank convenience) |
| **Status** | Draft v0.1 |
| **Date** | 2026-10-07 |

These principles bind [`spec.md`](./spec.md), [`design.md`](./design.md), and
[`tasks.md`](./tasks.md). When a requirement, design choice, or shipping deadline conflicts with
one of them, the principle wins and the conflict is resolved in writing — by amending this
document, not by making an exception in code.

A screen-monitoring tool is powerful and easy to point in a bad direction. These rules exist so
the direction is a deliberate, recorded decision rather than an emergent property of whoever is
closing a ticket at the time.

---

## P1 — Transparency is a product invariant, not a feature

**Amended 2026-10-11, and substantially narrowed.** What survives is the indicator: the
monitored person can always tell that monitoring is *running*. What they can no longer learn
from the agent is what is captured, how often, how long it is kept, or who can see it — the
notice and the "what is monitored" screen that answered those are gone.

- No covert mode, hidden build, silent flag, or "demo" configuration that suppresses the
  indicator. The agent **terminates** rather than running without a visible indicator
  ([`spec.md` FR-C2](./spec.md#51-transparency-and-consent--fr-c)). This still holds.
- ~~No capture before a recorded acknowledgement of the current disclosure
  ([FR-C1](./spec.md#51-transparency-and-consent--fr-c)).~~ **Struck 2026-10-11.** Capture
  begins as soon as the agent starts. Struck rather than deleted, because the thing this
  product no longer promises should be as legible as the things it does.
- The [non-goals](./spec.md#3-non-goals-explicitly-out-of-scope) — keylogging, audio, webcam,
  remote control, credential capture, covert operation — are not backlog items. Reopening any of
  them requires a documented legal review and an amendment to this file, recorded with a date and
  an owner.

> A request to "just add a stealth option for testing" is a request to violate P1. The answer is
> no, and the reason is written here so it does not have to be re-argued.

## P2 — Watching the watchers

Supervisory access is itself monitored, and supervisors know it.

- Every screenshot view, preview, download, and export writes an `AccessLog` row **before** any
  bytes are served. A code path that serves an image without that write is a defect, and
  [T-510](./tasks.md#m5--retention-security-hardening-and-scale) is the test that keeps it one.
- Media is never statically served, never cached in a shared proxy, and never reachable by URL
  guessing.
- The audit log is append-only, readable by an `auditor` role that cannot change anything, and
  not deletable through any interface we ship.
- The review UI states plainly that supervisor views are logged.

## P3 — Gaps are explained, never silent

Any interval without captures is attributed to a cause — idle, paused, offline, blocked,
overflow, revoked. An unattributed gap is rendered as `unexplained` and treated as a bug.

Silence is the most dangerous output a monitoring system can produce: it reads as either "nothing
happened" or "the tool failed", and those have opposite consequences for the person being
reviewed. We never make the reader guess.

## P4 — Bounded collection, bounded lifetime

- Capture only what a requirement names. No speculative "collect it now, we might want it later".
- Retention has a default (30 days), is enforced by a job that deletes **files and rows**, and is
  verified by an automated test rather than assumed
  ([FR-D4](./spec.md#58-server--administration--fr-d), [T-500](./tasks.md#m5--retention-security-hardening-and-scale)).
- ~~The monitored person can always pause, within a policy budget, and a pause is never silently
  denied.~~ **Struck 2026-10-11** — see the amendment log. Pausing is no longer in the product.
  Struck rather than deleted so the principle this version of Oversee does *not* hold is still
  legible to anybody reading it.
- Deny by default: a supervisor with no scope sees nothing; an out-of-scope id returns `404` so
  existence is not leaked.

## P5 — Durability over throughput

An acknowledged capture is never lost, and a half-written one is never presented as real.

- Spool to disk before any network I/O; delete the spool entry only after a 2xx completion.
- Image bytes land on the filesystem *before* the database row is committed, so a crash leaves a
  recoverable orphan file rather than a row pointing at nothing.
- When the server cannot accept data, the agent backs off and keeps spooling. Dropping data is a
  last resort, and when the ring buffer does drop, it records exactly what it dropped.

## P6 — The contract is generated, never hand-written

The OpenAPI schema produced by the server is the single source of truth for the C# client. The
client is generated in CI and a drift check fails the build
([T-220](./tasks.md#m2--ingest-api-and-client-contract)). Nobody hand-maintains a DTO on the
other side of the wire.

## P7 — Acceptance is an observable condition

**Amended 2026-10-11.** This principle used to require automated tests, and required the
security regressions to be non-skippable CI gates. The automated suite has been removed from the
project at the owner's instruction and there is no CI; the log below records it.

What survives, because it is the part that was actually load-bearing: "done when" is an
observable condition, never "code written". A step is finished when somebody has watched the
behaviour happen — the type checker, `manage.py check`, the compiler, and a real agent against a
real server — and written down in [`plan.md`](./plan.md) what they saw, including the times it
differed from what was expected.

What is given up, stated plainly rather than papered over: the security regressions this
principle named — cross-device write, scope leak, unlogged access, audit tampering, secret
leakage — are no longer verified by anything that runs on its own. They were caught by tests
that no longer exist, and nothing now notices if one of them regresses.

## P8 — The spec changes before the code does

This is a spec-driven project. The order is: amend [`spec.md`](./spec.md) → amend
[`design.md`](./design.md) → add or change tasks in [`tasks.md`](./tasks.md) → implement.

- A PR that changes observable behaviour without a matching requirement ID is incomplete.
- A requirement with no task, or a task with no requirement (outside explicit infrastructure), is
  a planning bug caught by the
  [traceability matrix](./tasks.md#traceability-matrix).
- Scope that arrives mid-implementation goes into the spec as a new requirement with a priority,
  or it does not get built. "While we're here" is not a priority.

## P9 — POC shortcuts live behind named seams

The single-machine POC takes real shortcuts — SQLite, local filesystem, inline tasks, no at-rest
encryption. Each is confined behind an interface (`BlobStore`, `TaskRunner`,
`TitleSearchBackend`) and listed in
[`design.md` §12](./design.md#12-production-migration-path) with its migration. A shortcut that
is not written down is technical debt nobody has agreed to.

Deferred security controls — at-rest blob encryption, signed audit entries — are recorded as
**known gaps**, not quietly omitted. The POC is not represented as production-ready, in any
document or any demo.

---

## Amending this document

Changing a principle requires: the amendment itself, the reason, the date, the owner, and — for
anything touching P1 or P2 — a recorded legal review. Amendments are appended below, never
rewritten in place.

| Date | Principle | Change | Owner | Review |
|---|---|---|---|---|
| 2026-10-07 | — | Initial version | engineering@tickerdb.com | — |
| 2026-10-11 | P4 | Pausing removed from the product. The monitored person can no longer suspend capture; the control, its budget and the policy fields behind it are gone. **Reason:** the owner judged the agent's UI larger than the product needs and asked for it to be removed, having been shown this principle first. What is given up is the person's only lever over their own monitoring — they can now ask an administrator and nothing else. P1 is untouched: the agent is still visible, still refuses to run without an indicator, and still captures nothing before the notice is acknowledged. | engineering@tickerdb.com | Not a P1/P2 change, so no legal review. Worth one before deployment in a jurisdiction where a right to interrupt monitoring is expected. |
| 2026-10-11 | P7 | Automated tests removed from the project; the principle rewritten around observable acceptance instead. **Reason:** the owner asked for all test code to be removed. The named security regressions are no longer verified by anything automatic, and the ImageSharp advisory suppressions in `Directory.Build.props` lose the IL test that was their justification. | engineering@tickerdb.com | — |
| 2026-10-11 | P1 | The monitoring notice and the "what is monitored" screen are removed, and capture begins the moment the agent starts. The consent gate is gone from both halves: the agent no longer asks, and the server no longer refuses an unconsented device with a 451. `ConsentRecord` is kept but never written again. **Reason:** the owner asked for an agent that runs immediately and shows only a username window, and reaffirmed it after being shown this principle. **What is given up:** a monitored person is no longer told what is captured, how often, how long it is kept, or who can see it, and never agrees to any of it. The indicator survives, so they can see *that* they are watched, not *what* is taken. This is the difference between monitoring somebody is aware of and monitoring they merely cannot hide from. | engineering@tickerdb.com | **A P1 change, so this row requires a recorded legal review and does not have one.** Consent and prior notice are a legal requirement for workplace monitoring in a number of jurisdictions, the EU and UK among them. Obtain that review before this is deployed to any machine but the owner's own. |
| 2026-10-13 | P1 | The agent's last window — the one that asked the person at the machine for a name — is removed. The agent now has no interactive UI at all: it installs, runs, and sends, showing only the FR-C2 tray indicator. A machine is identified instead by the IP address the server sees it connect from, shown to the supervisor beside the hostname. **Reason:** the owner runs this only on their own developers' machines and asked for an agent with nothing to click. **What is given up:** the monitored person can no longer set, or even see, their own name, and the agent offers them no surface beyond the tray icon. P1's core is untouched — the indicator is still present and the agent still refuses to run without it, so a person can still see *that* they are watched. | engineering@tickerdb.com | The indicator is unchanged, so no new legal review beyond the one the 2026-10-11 P1 row already records as owed before any deployment past the owner's own machines. |
| 2026-10-13 | P2 | Supervisors can now delete screenshots — a single capture, or a whole day for one person — which the Actors table previously forbade ("cannot delete data"). Every deletion writes an audit row naming the supervisor, what was deleted, and when. **Reason:** the owner asked for supervisors to be able to remove captures. **What is given up:** a supervisor can now destroy a capture, where before only the retention job could. The audit log still records each deletion and is itself append-only and undeletable, so the fact that something was removed cannot be erased even though the image is gone. | engineering@tickerdb.com | Not a P1 change. The act of deleting is logged and the log is immutable, so P2's "watching the watchers" still holds. |
