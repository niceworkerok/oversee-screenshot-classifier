# Oversee — Specification

| | |
|---|---|
| **Document** | `specs/spec.md` (WHAT and WHY) |
| **Status** | Draft v0.1 |
| **Date** | 2026-10-07 |
| **Owner** | engineering@tickerdb.com |
| **Related** | [`design.md`](./design.md) · [`tasks.md`](./tasks.md) · [`constitution.md`](./constitution.md) |

---

## 1. Summary

**Oversee** is a workforce screen-monitoring platform for organizations that need an
auditable record of activity on company-owned Windows workstations.

It has two halves:

1. **Oversee Agent** — a .NET 8 Windows desktop application that runs on a monitored
   workstation, captures periodic screenshots, and uploads them to the backend.
2. **Oversee Server** — a Django backend that ingests captures, stores them, and exposes
   a review surface where supervisors browse, search, and flag screenshots, plus a Django
   Admin surface for configuration and audit.

This POC release targets a **single-machine deployment** (SQLite + local filesystem) so the
full capture → upload → review loop can be demonstrated end-to-end before investing in
production infrastructure. See [`design.md` §12](./design.md#12-production-migration-path)
for the migration path.

## 2. Goals

| | Goal |
|---|---|
| G1 | A supervisor can see what a monitored workstation displayed at any point during a work session, within 60s of capture. |
| G2 | Capture survives network loss — nothing is lost while a laptop is offline. |
| G3 | Monitoring is **transparent by construction**: the monitored person can always tell it is running, and what is collected. |
| G4 | Every access to a screenshot by a supervisor is itself logged and reviewable. |
| G5 | Screenshot data has a bounded lifetime and is deleted automatically. |
| G6 | The agent is unobtrusive: < 3% average CPU, < 150 MB RSS, no visible UI stutter. |

## 3. Non-goals (explicitly out of scope)

These are excluded from the product, not merely deferred. Several are excluded on legal and
ethical grounds and **must not** be added without a documented legal review
(see [`constitution.md`](./constitution.md) P1).

- ❌ **Covert / stealth mode.** No build, flag, or config may hide the agent from the
  monitored user. There is no "hidden" deployment variant.
- ❌ **Keystroke logging** of content (key *counts* for idle detection only — never text).
- ❌ **Webcam, microphone, or audio capture.**
- ❌ **Remote control / remote desktop / file exfiltration** from the client.
- ❌ **Credential, clipboard, or password-field capture.**
- ❌ Monitoring of personal (BYOD / non-company-owned) devices.
- ❌ **Automated disciplinary action.** Nothing in Oversee may act on a measurement it
  produces. A number is input to a conversation between people, never a trigger.
- ❌ **Inference from screenshot pixels.** No OCR, no vision model, no classification of
  image content. A guess nobody can inspect or correct has no place in a record used to
  judge someone's work.
  *Amended 2026-10-09: time categorisation from observed foreground application is now in
  scope as `FR-T1`–`FR-T4` (§5.9). That is observation against readable rules, not
  inference from images, and it replaces the previous blanket exclusion of "productivity
  scoring". See [`plan.md` §2.1](./plan.md#21-specmd-3--time-categorisation).*
  *Amended 2026-10-17: classification of image content by the screen classifier is now in
  scope as `FR-K1`–`FR-K4` (§5.10), and only as a labelled guess that never measures work.
  OCR and every other inference from pixels stay excluded. The reason above still governs: a
  classification is shown with its scores so it can be inspected, and nothing is computed
  from it. See [`plan.md` §2.9](./plan.md#29-screenshot-classification-2026-10-17).*
  *Amended 2026-10-19 at the owner's instruction: the classifier's guesses are now what the
  review page shows and counts. The last clause above no longer holds — figures are computed
  from them. The owner's reason is that the rules in `FR-T2` read the window title, and a
  title says what a tab was called rather than what was being done, so the picture is the
  better evidence of the two. OCR and every other inference from pixels stay excluded. See
  [`plan.md` §2.10](./plan.md#210-the-classifier-becomes-the-measure-2026-10-19).*
- ❌ Multi-tenant SaaS isolation (POC is single-organization).
- ❌ macOS / Linux agents.
- ❌ Timelapse / video encoding.

## 4. Actors

| Actor | Description | Primary surface |
|---|---|---|
| **Monitored User** | Employee using a company Windows workstation. Not a server account holder in the POC; identified by the device and the IP address it connects from. | Oversee Agent tray icon (no other UI) |
| **Supervisor** | Reviews captures for the devices in their assigned scope. Cannot change policy. May delete captures, and every deletion is audited (FR-R8). | Review SPA |
| **Administrator** | Enrolls devices, sets capture policy and retention, manages supervisors, reads audit log. | Django Admin |
| **Agent** (machine actor) | The client software itself, authenticated as a device, not a person. | REST API |

## 5. Functional requirements

Each requirement has an ID, a priority (**P0** = POC-blocking, **P1** = POC-complete,
**P2** = post-POC), and acceptance criteria. Implementing task IDs are listed in
[`tasks.md`](./tasks.md).

### 5.1 Transparency and consent — `FR-C*`

> **Amended 2026-10-13.** The agent has no windows any more. Of the requirements below, the
> ones that described a window the person interacted with — FR-C1 (disclosure), FR-C4
> (self-service view), FR-C5 (pause) — are gone, struck in the constitution's 2026-10-11 and
> 2026-10-13 amendments and left here only so the history is legible. What remains in force is
> FR-C2 (the tray indicator, now the agent's only visible surface), FR-C6 (blocklist
> suppression), and FR-C7 (own screen only). Capture is no longer gated on anything the person
> does; it begins when the agent starts.

**FR-C1 — Disclosure before first capture** · P0
On first run the agent displays the organization's monitoring disclosure (fetched from the
server) and records an explicit acknowledgement before any capture occurs.

- *Given* a freshly enrolled agent that has never captured
- *When* it starts
- *Then* a non-dismissable disclosure window is shown stating what is captured, how often,
  how long it is retained, and who can view it
- *And* no screenshot is captured until the user clicks **I understand**
- *And* a `ConsentRecord` (user, device, policy version, UTC timestamp) is persisted
  server-side before the first capture is accepted.

**FR-C2 — Persistent visible indicator** · P0
**Amended 2026-10-13.** The tray icon is now the agent's *only* visible surface: every other
window has been removed (see the constitution's 2026-10-13 P1 amendment), so the indicator is
the single thing a monitored person sees of the agent. While monitoring is active the tray
icon is visible in its "recording" state. The agent exits if it cannot create the tray icon.

- *Given* monitoring is active
- *When* the user inspects the notification area
- *Then* the Oversee icon is present in recording state, and hovering shows
  "Monitoring active — last capture HH:MM:SS"
- *And* if tray icon creation fails, the agent logs a fatal error and terminates without
  capturing.

**FR-C3 — Capture notification** · P1
Each capture produces a perceptible signal — a 2-second tray icon flash — so capture is
observable in real time, not merely inferable.

**FR-C4 — Self-service transparency view** · P1
The monitored user can open a local window listing their own captures from the last 24h
(timestamp + thumbnail) and the current effective policy.

**FR-C5 — Privacy pause** · P1
The user can pause capture for a bounded interval (default 15 min; maximum and daily budget
set by policy). Pauses are always permitted up to budget, always logged, never silently
denied.

- *Given* policy allows 60 pause-minutes/day and 20 are used
- *When* the user requests a 15-minute pause
- *Then* capture stops within 1s, the tray icon shows "paused", and a countdown is displayed
- *And* a `PauseEvent` with the reason string is sent to the server and is visible to
  supervisors
- *When* the daily budget is exhausted
- *Then* the request is refused with the remaining budget shown, and the refusal is logged.

**FR-C6 — Sensitive-application blocklist** · P1
Policy may define a blocklist of process names and window-title regexes (banking, health
portals, password managers). When a blocklisted window is foreground the capture is
suppressed verifiably: the agent uploads a **placeholder** record marked
`suppressed_blocklist` with no image bytes.

**FR-C7 — Own screen only** · P0
The agent captures only the physical displays attached to its own machine. No requirement or
code path may cause it to capture another machine's output.

### 5.2 Agent — enrollment and identity — `FR-A*`

**FR-A4 — Machine identity by IP** · P0
**Added 2026-10-11; amended 2026-10-13.** The agent no longer asks the person at the machine
for anything — the name window is gone along with the rest of the agent's UI. A machine is
identified instead by the IP address the server records when the agent connects, held on the
device as `last_seen_ip` and shown to the supervisor beside the hostname. This is what the
supervisor recognises a developer's PC by.

> ~~When an agent first joins, the person at the machine is asked once for a name, stored as
> `registered_username` and shown beside its screenshots. The agent can never change it
> afterwards. A name the monitored person could rewrite is not an identity — it is a field
> they can empty the moment a day looks bad.~~ **Struck 2026-10-13.** The person is asked for
> nothing now, so there is no name of their own to protect. `registered_username` stays as an
> optional label a supervisor may set from the Users page; it is never written by the agent.

**FR-A1 — ~~Token enrollment~~ Open enrollment** · P0
**Amended 2026-10-10 and again 2026-10-11; see `plan.md` §2.6.** Enrolment now carries no
credential at all: any machine that can reach the server joins the organization named by
`OVERSEE_ENROLMENT_ORG`. The original requirement follows, struck, because what it protected
against is now unprotected and that should be legible rather than deleted.

> ~~A device is enrolled by entering a single-use, time-limited enrollment token issued by an
> administrator. On success the agent receives and securely stores device credentials.~~

- *Given* a valid unexpired token and a device not already enrolled
- *When* the token is submitted
- *Then* a `Device` record is created with hostname, OS version, machine fingerprint,
  display topology, and agent version
- *And* the agent receives a device ID + refresh credential, stored under Windows DPAPI
  scoped to the local machine
- *And* the token is marked consumed and cannot be reused
- *Given* an expired, consumed, or unknown token
- *When* submitted
- *Then* enrollment fails with a distinguishable error and the attempt is logged server-side.

**FR-A2 — Credential rotation** · P1
Device access tokens are short-lived (15 min) and refreshed with a rotating refresh token.
Refresh-token reuse invalidates the device and raises an admin alert.

**FR-A3 — Remote revocation** · P0
An administrator can revoke a device. The agent stops capturing within one policy-poll
interval (≤ 5 min) and purges its local spool.

**FR-A4 — Tamper reporting** · P2
The agent reports abnormal termination, clock skew > 5 min, and spool-file tampering on next
start.

### 5.3 Agent — capture — `FR-P*`

**FR-P1 — Interval capture** · P0
**Amended 2026-10-11, and again 2026-12-11.** Capture all displays every
`capture_interval_seconds` (policy; default **300**, range 30–3600), with ±`interval_jitter_pct`
jitter to avoid lockstep load. The default was 60 until 2026-12-11. A device takes the default
when it first joins, and a supervisor can set each device's interval separately.

The interval is now a floor the agent must meet rather than a target it may miss. Every
interval produces a record: a picture when there is one to take, and a row naming the reason
when there is not. There is no condition under which a minute passes unaccounted for.

**FR-P2 — Activity-triggered capture** · P0
Additionally capture when a *significant* activity change occurs, rate-limited to at most
one extra capture per `min_capture_gap_seconds` (default 30):

- the foreground window handle changes **and** the process name differs from the last
  capture, or
- the foreground window title changes by > 40% normalized edit distance, or
- the session returns from idle (FR-P3), or
- display topology changes (monitor attached/detached, resolution change).

**FR-P3 — ~~Idle suppression~~ Idle labelling** · P0
**Amended 2026-10-11. Idle no longer stops capture.** The owner's rule is that capture never
skips, so `idle_threshold_seconds` (default 300) now only *labels* time: input quieter than
the threshold is reported as an idle interval and shown as such on the review pages. The
screenshots continue at the normal interval throughout.

This was also the behaviour the code already had — the capture path never consulted the
threshold — so the amendment makes the written rule match what shipped rather than changing
it. What follows was the previous requirement, kept struck so the change is legible:

> ~~After `idle_threshold_seconds` with no input (`GetLastInputInfo`), capture stops and an
> `IdleStarted` event is emitted. On next input, capture resumes with an immediate capture
> and an `IdleEnded` event carrying the idle duration.~~

- *Given* idle threshold 300s and the user leaves at 10:00:00
- *When* 10:05:00 passes with no input
- *Then* no further periodic captures occur and `IdleStarted(at=10:05:00)` is queued
- *When* input occurs at 11:30:00
- *Then* a capture is taken within 2s and `IdleEnded(duration=5100s)` is queued
- *And* the gap renders as an explicit idle band in the review timeline — never as missing
  data.

**FR-P4 — Multi-monitor** · P0
One image per display per capture, grouped under a single `CaptureGroup` sharing one
timestamp. Each image records display index, bounds, scale factor, and whether it held the
foreground window.

**FR-P5 — Locked / RDP / secure-desktop handling** · P0
**Amended 2026-10-11.** The agent now *attempts* a capture every interval regardless of
session state, instead of refusing when it cannot read the foreground. What it may not do is
invent one: a frame that comes back blank is discarded and the moment is recorded with a
reason.

A locked workstation therefore appears as an unbroken run of one-minute records carrying the
reason `locked`, never as a gap.

**Known limit, stated because the requirement cannot be met in full.** A process inside the
user's session cannot photograph the Windows lock screen. When the workstation locks, the
secure desktop becomes the input desktop; `GetForegroundWindow` returns 0 and
`OpenInputDesktop` is refused, both confirmed on the owner's machine on 2026-10-11, and a
screen grab from the user session returns black. Photographing it would require the agent to
run as a SYSTEM service able to switch desktops, which is a different architecture and is
recorded as a decision nobody has taken. Until then "do not skip" is honoured as *record
every interval*, not as *produce a picture of every interval*.

A failed capture must never produce a partial or black image upload.

**FR-P6 — Near-duplicate suppression** · P1
If a capture's perceptual hash is within Hamming distance 3 of the previous capture for the
same display, upload only a metadata record referencing the prior image (`duplicate_of`), not
the bytes. A full keyframe is still uploaded at least every `keyframe_interval` (default
30 min) regardless of similarity.

**FR-P7 — Encoding** · P0
Images are encoded WebP, quality 70, long edge capped at 1920px, aspect ratio preserved.
Target ≤ 250 KB per 1920×1080 frame.

**FR-P8 — Cursor and region redaction** · P2
Cursor position is composited in. Policy-specified screen regions are blacked out before
encoding.

### 5.4 Agent — spooling and upload — `FR-U*`

**FR-U1 — Durable local spool** · P0
Every capture is written to a local SQLite spool + image file **before** any upload is
attempted. No capture is lost across process kill, crash, or power loss.

**Restated 2026-10-11 at the owner's request, as a rule rather than an implementation note.**
An unreachable server never stops capture. The agent keeps taking screenshots on the normal
interval and keeps them locally; when the server comes back it uploads everything it did not
manage to send, oldest first. The only thing that may discard a capture is the spool quota
(`max_spool_mb`, default 2048), and a discard is itself reported as a `CaptureGap` naming the
window and the count, so a machine offline long enough to overflow still explains the hole.

- *Given* 40 unsent captures in the spool
- *When* the process is killed (`TerminateProcess`) and restarted
- *Then* all 40 are still present and upload resumes automatically.

**FR-U2 — Chunked resumable upload** · P0
Uploads are chunked (default 1 MiB). An interrupted upload resumes from the last
server-acknowledged chunk rather than restarting.

- *Given* a 4-chunk upload where chunks 0–2 are acknowledged
- *When* the connection drops and is restored
- *Then* the agent queries upload state and sends only chunk 3
- *And* the server rejects completion unless the assembled SHA-256 matches the declared
  digest.

**FR-U3 — Offline tolerance and backoff** · P0
While the server is unreachable the agent keeps capturing and spooling, retrying with
exponential backoff (1s → 5 min, full jitter). It tolerates ≥ 72h offline at default interval
without data loss.

**FR-U4 — Disk quota ring buffer** · P0
The spool is capped (`max_spool_mb`, default 2048). At the cap the **oldest** unsent captures
are dropped first, each drop recording a `SpoolOverflow` event with count and time range so
the review timeline shows an explicit gap rather than silence.

**FR-U5 — Bandwidth ceiling** · P1
Upload throughput is capped at `max_upload_kbps` (default 512; 0 = unlimited), with an
optional metered-connection policy that defers upload until unmetered.

**FR-U6 — Idempotent ingest** · P0
Every capture carries a client-generated UUIDv7. Re-uploading the same UUID returns the
existing record (HTTP 200, not a duplicate row). A spool entry is deleted only after a 2xx
completion.

**FR-U7 — Event batching** · P1
Activity events (`IdleStarted`, `IdleEnded`, `SessionStateChanged`, `PauseEvent`,
`AppFocusChanged`, `SpoolOverflow`) are batched and flushed at most every 60s, or immediately
when more than 100 are queued.

**FR-U8 — Heartbeat** · P0
A heartbeat every `heartbeat_interval` (default 60s) reports agent version, spool depth, last
capture time, pause state, and clock offset. A device with no heartbeat for 3 intervals shows
as **offline** in the review UI.

### 5.5 Agent — policy and lifecycle — `FR-L*`

**FR-L1 — Server-driven policy** · P0
All capture parameters come from a server policy document fetched at startup and every
`policy_poll_interval` (default 300s). The agent caches the last-known-good policy for
offline use and never falls back to a more aggressive policy than the one last served.

**FR-L2 — Autostart and resilience** · P1
The agent starts at user logon, restarts after unexpected exit with backoff, and runs a
single instance per session (named-mutex guard).

**FR-L3 — Clean uninstall** · P1
Uninstall removes binaries, local spool, and stored credentials, and notifies the server so
the device is marked `decommissioned`.

**FR-L4 — Agent self-update** · P2
Signed update packages, staged rollout, automatic rollback on crash loop.

### 5.6 Server — ingest API — `FR-S*`

**FR-S1 — REST ingest API** · P0
A versioned REST API (`/api/v1/`) with an OpenAPI 3.1 schema covering enrollment, token
refresh, policy fetch, upload session create/chunk/complete, event batch, and heartbeat. The
schema is the contract from which the C# client is generated.

**FR-S2 — Device-scoped authorization** · P0
A device token may only write data for its own device. Any cross-device write attempt is
rejected with 403 and logged as a security event.

**FR-S3 — Ingest validation** · P0
Reject uploads that exceed `max_image_bytes`, fail digest verification, are not a decodable
WebP/PNG/JPEG, declare a timestamp more than 24h in the future, or belong to a revoked device.

**FR-S4 — Thumbnailing** · P0
On upload completion the server derives a 320px-long-edge thumbnail and a 1280px preview, and
records image dimensions, byte size, and perceptual hash.

**FR-S5 — Ingest rate limiting** · P1
Per-device limits (default 120 captures/hour, 20 MB/hour) returning 429 with `Retry-After`.
Limit breaches raise an admin alert instead of silently discarding data.

### 5.7 Server — review surface — `FR-R*`

**FR-R1 — Device roster** · P0
Supervisors see the devices in their scope with online state, last capture time, today's
capture count, pause state, and spool depth. **Amended 2026-10-13:** each device also shows
the IP address it last connected from, which is how a supervisor recognises a developer's PC
now that the agent asks for no name (FR-A4).

**FR-R2 — Timeline view** · P0
For a device and a date, a chronological strip of thumbnails with explicit visual bands for
idle, paused, offline, blocklist-suppressed, and spool-overflow gaps.

- *Given* a device with captures 09:00–17:00 and an idle gap 12:00–13:00
- *When* a supervisor opens that day
- *Then* thumbnails render in time order with a labelled idle band for the gap
- *And* opening any screenshot writes an `AccessLog` row **before** the image bytes are
  served.

**FR-R3 — Grid / contact-sheet view** · P1
A paginated thumbnail grid across devices for a time range, with keyboard navigation and a
lightbox at preview resolution plus a link to full resolution.

**FR-R4 — Filtering and search** · P1
Filter by device, OS user, date/time range, foreground process name, window-title substring,
flag state, and capture reason. Window-title search uses a database index, not a table scan.

**FR-R5 — Flagging and notes** · P1
A supervisor can flag a screenshot with a reason and attach a note. Flags are visible to other
supervisors and administrators and appear in the audit log.

**FR-R6 — Export** · P2
Export a filtered set as a ZIP with a CSV manifest. Exports are audit-logged with the exact
filter used.

**FR-R7 — Scoped visibility** · P0
A supervisor can only read screenshots for devices in an assigned scope. Enumeration
endpoints and direct-ID fetches both enforce it; an out-of-scope fetch returns 404, not 403,
so existence is not leaked.

**FR-R8 — Supervisor deletion of captures** · P1
**Added 2026-10-13.** A supervisor can delete screenshots for a device in their scope: one
capture at a time, or a whole day for one person at once. Deletion is a hard delete of both
the image bytes and the database row, within the supervisor's scope only — an out-of-scope id
is the same 404 as FR-R7, never a deletion.

- *Given* a supervisor viewing a device in their scope
- *When* they delete a single screenshot, or clear a chosen day
- *Then* the image file and its row are removed, and an `AuditEvent` records the supervisor,
  the device, how many captures were deleted, and the day or screenshot id
- *And* the audit row survives the deletion: the picture is gone but the fact that it was
  deleted, and by whom, cannot be (P2).

This is the deliberate exception to "a supervisor cannot delete data" in the Actors table,
recorded in the constitution's 2026-10-13 P2 amendment.

### 5.8 Server — administration — `FR-D*`

**FR-D1 — Django Admin configuration surface** · P0
Administrators manage organizations, capture policies, enrollment tokens, devices, supervisor
accounts and scopes, retention rules, and the disclosure text through Django Admin.

**FR-D2 — Role model** · P0
Three roles — `admin`, `supervisor`, `auditor` (read-only, including read-only access to the
audit log). Role changes are audit-logged.

**FR-D3 — Audit log** · P0
Append-only log of: screenshot views and downloads, exports, policy changes, enrollment and
revocation, consent records, role changes, and login success/failure. Each entry records
actor, action, target, timestamp, and source IP. Not editable or deletable through any UI.

**FR-D4 — Retention and deletion** · P0
Per-policy retention (default 30 days). A scheduled job hard-deletes expired image files and
their database rows, writing a deletion summary to the audit log. Deletion is verified by an
automated test, not assumed.

**FR-D5 — Subject access request** · P1
An administrator can export everything held about one monitored user — captures, events,
consent records, and the list of who viewed their screenshots — in one archive.

**FR-D6 — Legal-hold exemption** · P2
Specific devices or time ranges can be exempted from retention deletion, with a reason and an
expiry.

### 5.9 Time categorisation — `FR-T*`

> Added 2026-10-09. Supersedes the blanket exclusion of "productivity scoring" in §3.
> Inference from screenshot pixels and automated disciplinary action remain excluded.

**FR-T1 — Observed application time** · P0
The agent reports which application held the foreground, and for how long, as explicit closed
intervals. This is observation of process name, window title and idle state — not inference
from image content.

- *Given* a workstation where the user works in an editor for 20 minutes, then a browser for 5
- *When* the intervals are reported
- *Then* two intervals exist with those durations and process names
- *And* their durations sum to the elapsed wall-clock time, leaving no unattributed remainder.

**FR-T2 — Readable rules** · P0
An administrator defines ordered rules mapping a process name or a window-title pattern to a
category. The rules are the entire algorithm: there is no model, no weighting, and no training.
Correcting a wrong answer means editing a rule.

*Amended 2026-10-19 at the owner's instruction:* the review pages no longer read these rules.
They still run — intervals are reported, rules still match, and the categories stay editable — but
what a supervisor sees is the classifier's guess instead (`FR-K3`). The cost is that the one
mechanism in the system that a person could inspect and correct by hand no longer reaches the
screen, and the figures on screen can only be changed by re-scoring with a model. The rules are
kept rather than deleted so this is reversible.

**FR-T4 — The starting categories** · P0
**Added 2026-10-11, revised the same day.** A new organization starts with seven categories
plus an automatic eighth. The first revision named them after tools — one was "Googling or
AI" — which can never answer "what was this person doing", so they are now named for the
activity. They are checked in this order, first match winning:

| Order | Category | What it means | Recognised by |
|---|---|---|---|
| 10 | Development | Writing, running and shipping code | Editors, IDEs, terminals, git, GitHub |
| 20 | Job marketplaces | Finding and bidding for work | Upwork, Freelancer, Fiverr, job boards, proposals |
| 30 | Training | Structured learning, not ad-hoc lookup | Course platforms, tutorial sites |
| 40 | Communication | Talking to people | Chat, email, calls, meetings |
| 50 | Design | Visual and media work | Figma, Photoshop, Illustrator, video tools |
| 60 | Entertainment | Not work | Games, streaming, social media |
| 90 | Research | Looking something up while working | Documentation, Stack Overflow, search, AI assistants |
| — | Uncategorised | No rule claimed it | Automatic, and cannot be configured away |

They are defaults, not fixtures: `setup` writes them only into an organization that has none,
and never restores or overwrites one an administrator has edited.

**Three limits on what these numbers mean.** Most of this happens in a browser, so most rules
match the window title — and a title is whatever the site called itself, so a documentation
tab left open all afternoon counts as research whether or not anybody read it. Research and
Training overlap at the edges; the split is by site type, which is a convention rather than a
measurement. And an AI assistant always lands in Research, including when it is being used to
write code, because nothing observable separates the two and guessing would be the inference
this product refuses to make.

- *Given* a rule mapping `Code.exe` to "Coding"
- *When* the day is summarised
- *Then* time in that process counts as Coding
- *And* changing the rule and recomputing changes the answer, with no other step involved.

**FR-T3 — Uncategorised time and gaps are shown as themselves** · P0
Time matching no rule is reported as **Uncategorised**. Time for which no agent data exists is
reported as a **gap**, separately from idle.

- *Given* a day with 1h in an unrecognised application and 2h with the machine switched off
- *When* the day is summarised
- *Then* 1h is Uncategorised and 2h is a gap
- *And* neither is folded into idle or into any named category, because "we do not know" and
  "they were present but inactive" are different facts about a person's day.

**FR-T4 — The measured person can see their own figures** · P1
A monitored user can view their own daily breakdown for their own device.

- *Given* a developer whose device reported yesterday
- *When* they open their own view
- *Then* they see the same categories and totals their supervisor sees for that device
- *And* they can see no other device.

### 5.10 Screenshot classification — `FR-K*`

> Added 2026-10-17. Narrows the §3 exclusion of "inference from screenshot pixels" to allow
> exactly this, and nothing more. The classifier and its AWS pipeline are specified in
> `server/ai/specs/`; this section covers what the server keeps and how it may be used.

**FR-K1 — A classification is stored with the image** · P1
Each stored image can carry one classification from the classifier pipeline: a status (`done`
or `failed`); for `done`, a score per category (`code`, `doc`, `chat`, `email`, `web`, `other` —
the classifier's own set, unrelated to the FR-T4 categories) and the top category, which the
server works out as the highest score, the first in the message's order on a tie; for `failed`,
the error; and in both cases the model that produced it and when. It is stored on `ImageAsset`,
because identical frames share one image and are classified once.

- *Given* an uploaded screenshot whose image the pipeline scores `doc` highest
- *When* the result arrives (FR-K4)
- *Then* that image's classification is `done` with the six scores, top `doc`, the model and the time
- *And* every screenshot sharing that image shows the same classification.

**FR-K2 — Always shown as a labelled guess** · P1
Wherever a classification appears, it is labelled as an automatic guess from the picture and
shown with its scores, never as a bare category stated as fact. An image with no
classification says so rather than showing a default.

*Amended 2026-10-18 at the owner's instruction:* on the review page the word under each picture
is that picture's top category alone, without a visible "guess" marker; the label and the scores
are in the picture's hover text ("Automatic guess from the picture: …"). Each screen of a
multi-display moment shows its own result. The cost: a supervisor who never hovers sees a bare
category and may read it as fact.

*Amended 2026-10-19 at the owner's instruction:* the review page's headline answer for one
picture is its top category alone — an image scored `code` 0.60 and `other` 0.30 reads simply as
code. The scores of a single picture stay reachable on that picture, labelled there as an
automatic guess. The cost: a top category of 0.26 and one of 0.99 look identical at a glance, so
a supervisor reading only the charts cannot tell a confident guess from a coin toss.

*Amended again 2026-10-19, later the same day, at the owner's instruction:* the charts carry no
labelled-guess wording of their own, and no note that the minutes are approximate. Both lines
were removed from the review page. What is left of this requirement is the hover text on a single
picture. A supervisor who reads only the charts is now shown a model's opinion of somebody's day
as a plain figure, with nothing on the page saying it is a guess or that its minutes are
estimated.

- *Given* an image scored code 0.41, doc 0.38
- *When* a supervisor views it
- *Then* they see that it is a guess, and both scores, so they can see how close it was.

**FR-K3 — The guess is the measure, and no action follows from it** · P0
**Rewritten 2026-10-19 at the owner's instruction.** It previously read: "A classification never
feeds the FR-T categories, the daily summary, any total or ranking, or any automated action. It
describes a picture; it does not measure a person." The owner decided the opposite for the first
half. The review page's category for a picture, the split of a day across the six classifier
categories, and the charts that show it are now all computed from classifications.

What still holds, unchanged and still P0: no automated action of any kind follows from a
classification, and §3's exclusion of automated disciplinary action is untouched. A figure built
from classifications is always presented as built from guesses (FR-K2), and a picture the
classifier has not scored is counted as unclassified rather than as any category.

Three consequences are accepted openly, because they are the reason the old rule existed. A
figure on the dashboard is now only as good as the model: re-scoring a day with a different model
may change what that day appears to have been spent on. A wrong guess can no longer be corrected
by editing a rule, which is what `FR-T2` was for; it can only be re-scored. And minutes derived
from classifications are approximate, because the classifier labels single pictures taken at an
interval rather than measuring elapsed time.

- *Given* a day of screenshots, some classified `code` and some not yet classified
- *When* a supervisor reads the day's split
- *Then* the classified pictures are counted into their top category, the unclassified ones are
  shown as unclassified rather than hidden or defaulted
- *And* nothing in the system acts on any of it.

**FR-K4 — Results arrive through one protected endpoint** · P1
The pipeline delivers each result to `POST /api/v1/classifier/results`, in the contract of
`server/ai/specs/aws-pipeline/spec.md` §6.1. The server accepts only a request carrying the
shared token in `X-Oversee-Token`, matches the image by `sha256`, and answers within 5 seconds:
`2xx` when saved or when no such image exists (for example deleted since), `401` for a wrong or
missing token, `400` for an unusable message, `5xx` when it could not save. Saving the same
result twice changes nothing.

- *Given* a result for an image the server holds
- *When* it is delivered twice, once with a wrong token
- *Then* the wrong-token request gets `401` and changes nothing, the other is saved, and a repeat of it gives the same stored values.

## 6. Non-functional requirements

| ID | Requirement |
|---|---|
| **NFR-1** *Agent footprint* | ≤ 3% average CPU on a 4-core machine over any 10-min window; ≤ 150 MB RSS; ≤ 1% of one core when idle-suppressed. |
| **NFR-2** *Capture latency* | A capture completes (grab → encode → spooled) in < 500 ms for two 1080p displays. |
| **NFR-3** *End-to-end freshness* | Online, a capture is visible in the review UI within 60s of capture (p95). |
| **NFR-4** *Review responsiveness* | Timeline for one device-day (≤ 500 captures) renders in < 1.5s p95 on the POC box; thumbnail requests < 200 ms p95. |
| **NFR-5** *POC capacity* | 10 concurrent devices, 3-min interval, two displays → ~9.6k images/day, ~2.4 GB/day at 250 KB. SQLite + local FS must sustain this. Documented ceiling: **20 devices**; beyond that, migrate (design §12). |
| **NFR-6** *Durability* | No acknowledged capture is lost. Image bytes and DB row are committed as one unit — an orphaned file, or a row without bytes, is a bug, not an acceptable state. |
| **NFR-7** *Transport security* | HTTPS (TLS 1.2+) to any public host, and the agent rejects untrusted certificates with no user override. **Amended 2026-10-13:** plain `http` is also allowed to a private address — loopback or a LAN range (10/8, 172.16/12, 192.168/16, 169.254/16, IPv6 ULA/link-local) — so an office can run the server on the local network with no certificate. The trade is that on such a LAN screenshots and the device token are unencrypted in transit; a plain-`http` *public* host is still refused, because that is the case where they would cross the internet in the clear. To encrypt the LAN too, give the server a certificate and use its `https` address. |
| **NFR-8** *Secret handling* | Device credentials under DPAPI (`LocalMachine`); server secrets from environment, never in the repo. No secret, token, or image path is ever written to agent or server logs. **Amended 2026-10-13:** the agent's credential and policy-cache files are readable by the interactive user, not only SYSTEM and Administrators, because the agent runs in the signed-in person's session (so its indicator shows) and a standard-user developer could otherwise not read the token it just wrote — the agent re-enrolled forever and never monitored. The trade: that person can read and decrypt their own device token. Machine-scope DPAPI already decrypted for anyone on the box, a standard user still cannot stop the SYSTEM keeper, and a copied token is usable only until the device is withdrawn. |
| **NFR-9** *Observability* | Structured JSON logs on both sides with a correlation ID propagated agent → server; `/healthz` and `/readyz`; counters for ingest rate, upload failures, spool depth, 4xx/5xx. |
| **NFR-10** *Separable design* | Capture, encoding, spool, and upload sit behind interfaces; a fake screen source lets the whole agent pipeline run headless, with no desktop session. |
| **NFR-11** *Timezone correctness* | All timestamps stored UTC with the capture-time IANA zone recorded alongside; the review UI renders in the supervisor's chosen zone and shows device local time too. |
| **NFR-12** *Accessibility* | Review SPA meets WCAG 2.1 AA for keyboard navigation, focus order, and contrast. |
| **NFR-13** *Supported platforms* | Agent: Windows 10 21H2+ / 11, x64 and arm64, per-monitor-DPI-aware. Server: Linux or Windows, Python 3.12+. |

## 7. Key domain concepts

| Term | Meaning |
|---|---|
| **Device** | One enrolled Windows machine. The unit of enrollment, authorization, revocation, and supervisor scoping. |
| **Capture Group** | All images from one capture instant across displays; shares a timestamp, reason, and foreground-app context. |
| **Screenshot** | One image for one display within a capture group. |
| **Capture reason** | Why a capture happened: `interval`, `activity`, `resume_from_idle`, `topology_change`, `manual_keyframe`. |
| **Activity Event** | A non-image timeline fact: idle start/end, session lock/unlock, pause, spool overflow, focus change. |
| **Policy** | Versioned, server-owned document of all capture parameters, blocklists, pause budgets, and disclosure text. |
| **Scope** | The set of devices a supervisor may view. |
| **Gap** | Any interval with no captures, always attributed to a cause (idle / paused / offline / blocked / overflow / revoked). An unattributed gap is a defect. |

## 8. Primary user journeys

**J1 — Device onboarding.** Admin creates an enrollment token in Django Admin → installs the
agent on the workstation → user enters the token → agent enrolls, fetches policy, shows the
disclosure (FR-C1) → user acknowledges → tray icon turns to recording → first capture appears
in the review UI within 60s.

**J2 — Daily supervision.** Supervisor signs in → roster shows 8 of 10 devices online → opens
one device's timeline for today → scrubs the day, sees a 1h idle band at lunch and a 15-min
user pause at 15:20 with reason "medical call" → opens a 14:05 capture at preview resolution →
flags it with a note. The view and the flag are both audit-logged.

**J3 — Offline laptop.** A laptop works offline for two days; the agent captures and spools
~960 images (≈240 MB, within quota). On reconnect it drains the spool with bandwidth capped at
512 kbps; the timeline backfills chronologically and the offline band is replaced by real
captures.

**J4 — Privacy pause.** The user must open a health portal. They click the tray icon →
**Pause 15 min** → enter a reason → capture stops within 1s and the icon shows paused with a
countdown. At expiry capture resumes automatically. The supervisor sees a paused band with the
reason, not a silent hole.

**J5 — Retention expiry.** A screenshot reaches 30 days. The nightly job deletes file and row
and writes `retention.purge count=N range=...` to the audit log. Any supervisor link to it now
returns a clean 404, not a broken image.

**J6 — Offboarding.** Admin revokes the device. Within 5 minutes the agent stops capturing,
purges its spool, and shows "monitoring ended". Existing captures remain until retention
expiry; new writes from that device are refused with 403.

## 9. Assumptions

1. Devices are company-owned and the organization has a lawful basis to monitor them; the
   legal basis and jurisdiction-specific notice are the deploying organization's
   responsibility. The product's job is to make monitoring **visible and bounded**.
2. The POC runs on one trusted host on a private network; HTTPS is terminated by a local
   reverse proxy with a self-signed or internal-CA certificate installed on clients.
3. One organization, ≤ 20 devices, ≤ 5 supervisors.
4. Monitored users are not server account holders in the POC; identity is
   (device, Windows account SID). Linking them to server `User` rows is post-POC.
5. Clocks are roughly NTP-synced; the server records its own receive time alongside the
   client-declared capture time and surfaces skew.
6. Screenshot bytes are stored unencrypted at rest on the POC host; filesystem permissions are
   the only control. At-rest encryption is a production requirement
   ([`design.md` §12](./design.md#12-production-migration-path)), not a POC one.

## 10. Risks

| ID | Risk | Mitigation |
|---|---|---|
| R1 | SQLite write contention under concurrent chunk uploads | WAL mode, short transactions, image bytes on the filesystem not in BLOBs, documented 20-device ceiling, load test in T-550 |
| R2 | Local disk exhaustion on the server | Capacity panel, retention job, 85% disk alert, reject ingest with 507 above 95% rather than corrupting state |
| R3 | Agent captures sensitive content despite the blocklist | Blocklist by process *and* title regex, user pause always available, subject-deletion flow (FR-D5), post-POC region redaction |
| R4 | The review UI becomes a surveillance tool with no accountability | Mandatory `AccessLog` write before bytes are served; audit log readable by `auditor`; supervisors are told their views are logged |
| R5 | Scope creep toward keylogging / covert mode | Hard non-goals in §3 and [`constitution.md`](./constitution.md) P1; revisiting requires explicit legal review |
| R6 | OpenAPI contract drifts from the C# client | Client models generated with NSwag from the live schema; regenerating the client surfaces any drift (T-220) |
| R7 | Timestamp disputes (agent clock wrong) | Store client and server times plus measured offset; flag captures with skew > 5 min in the review UI |

## 11. Acceptance — POC "done"

The POC is accepted when all **P0** requirements pass and this scenario runs on a clean
machine from a documented `docker compose up`:

1. Admin creates an enrollment token in Django Admin.
2. The agent installs on a Windows 11 VM, enrolls with that token, shows the disclosure, and
   records consent.
3. Two displays are captured on interval and on app switching for 30 minutes.
4. Network is disconnected for 10 minutes; capture continues and spools.
5. Network is restored; the spool drains with zero loss and zero duplicate rows.
6. Idle for 6 minutes produces a labelled idle band; resume produces an immediate capture.
7. A supervisor reviews the timeline, opens three screenshots, and flags one.
8. The audit log shows exactly those three views plus the flag, with actor and IP.
9. Admin revokes the device; capture stops within 5 minutes and the spool is purged.
10. Retention is set to 0 days and the purge job deletes all images and rows, logging the
    summary.

Each step maps to an automated or scripted test in [`tasks.md`](./tasks.md) milestone **M5**.
