# Oversee V1 — Implementation Plan

| | |
|---|---|
| **Document** | `specs/plan.md` — the single implementation plan for V1 |
| **Status** | Active |
| **Date** | 2026-10-09 |
| **Scope** | One administrator who is also the supervisor; five to ten monitored Windows developer workstations |
| **Target** | [`spec.md`](./spec.md) remains the long-term specification. This plan is the subset being built now, plus the amendments §2 records. |

---

## 1. Where the project actually stands

Verified by running the tools on 2026-10-09, not read from notes.

| Check | Result |
|---|---|
| `uv run pytest` | **406 passed** |
| `uv run ruff check .` | clean |
| `uv run mypy` | clean, 51 source files |
| `manage.py makemigrations --check` | no changes pending |
| `manage.py check` | no issues |
| `dotnet build` | succeeded, 0 warnings |
| `dotnet test` | **20 passed** |
| `dotnet format --verify-no-changes` | clean |

### 1.1 Built and committed

Server foundations: Django 5.2 project with split settings; SQLite in WAL mode; JSON logging with a
request id and secret redaction; `/healthz` and `/readyz`; an RFC 9457 error contract with 19
stable machine codes; `Organization` and versioned `CapturePolicy` with the immutability guard;
`UserProfile` with three roles and deny-by-default permission predicates; an append-only
`AuditEvent` with request-scoped actor binding and automatic receivers; UUIDv7 identifiers;
`Device`, `EnrollmentToken` and `DeviceCredential` models; enrolment token issuing and redemption.

Agent foundations: a four-project .NET 10 solution; `IClock` with a controllable fake; five
registered worker shells that start and stop cleanly; an architecture test keeping WPF out of the
capture pipeline.

### 1.2 On disk but **not committed**

`server/apps/devices/auth.py` and `server/tests/test_device_auth.py` — device access-token issuing
and JWT authentication. 27 of the 406 passing tests come from it. It works; it was never staged.
**Step V01 commits it before anything builds on it.**

### 1.3 Missing — this is the gap to a working system

There is **no HTTP API at all**. No app contains `views.py`, `serializers.py`, `urls.py`,
`permissions.py` or `admin.py`. The only routed paths are `/admin/`, `/healthz` and `/readyz`.
Concretely absent:

- No admin registrations, so an administrator cannot create an organization, policy or enrolment
  token without a Django shell.
- No capture models, no file storage for images, no access log.
- No consent record or endpoint — and a device starts in `pending_consent` with `may_capture`
  false, so **uploads cannot succeed until consent exists**. This is a hard sequencing
  constraint, not a nicety.
- No agent capture, encoding, spool, uploader, tray icon or enrolment screen.
- No dashboard of any kind.
- No OpenAPI schema route and no generated C# client.
- No activity categorisation.
- `web/` and `docs/` contain only placeholders.

### 1.4 Conflicts and blockers found

| # | Finding | Resolution |
|---|---|---|
| 1 | `spec.md` §3 lists productivity scoring as a non-goal, but V1 requires time categorisation | Amended in §2.1 below. Agreed with the owner. |
| 2 | `DEFAULT_AUTHENTICATION_CLASSES` has only session auth; device JWT auth is not wired in | V01 wires it per-view rather than globally, so a stray view cannot accidentally accept a device token |
| 3 | Constitution P2 requires an access-log row *before* image bytes are served, and no such model exists | `AccessLog` lands in V04 with the capture models, before any view can serve an image |
| 4 | `design.md` §4 specifies chunked resumable upload | Amended in §2.2: V1 uses a single POST. A 250 KB image on an office network is cheaper to retry whole. |
| 5 | `design.md` specifies a React review SPA | Amended in §2.2: Django templates. One reviewer does not justify a separate frontend build. |
| 6 | `design.md` §1 names Django 5.1 and .NET 8 | Both are past or near end of support. Amended in §2.2 to the versions actually in use: Django 5.2 LTS, .NET 10 LTS. |
| 7 | Live preview at a short interval would cost ~4 GB per device per month if retained | Two streams, §3.3. Live frames overwrite and are never retained. |

---

## 2. Amendments to the specifications

### 2.1 `spec.md` §3 — time categorisation

The single bullet forbidding "automated disciplinary action, productivity scoring, or ML-derived
behavioural inference from screenshots" is split. What remains forbidden:

- **Automated disciplinary action.** Nothing in Oversee may act on a measurement.
- **Inference from screenshot pixels.** No OCR, no vision model, no classification of image
  content. A guess nobody can inspect or correct has no place in a record used to judge someone.

What V1 adds, as new requirements `FR-T1`–`FR-T4`:

- **FR-T1** The agent reports which application was in the foreground, and for how long, as
  explicit intervals. This is observation, not inference.
- **FR-T2** An administrator defines readable rules mapping a process name or window-title pattern
  to a category. The rules are the whole algorithm, and correcting a wrong answer means editing a
  rule.
- **FR-T3** Time that matches no rule is reported as **Uncategorised**, and time with no agent
  data at all as a **gap**. Neither is silently folded into another category or into idle.
- **FR-T4** A monitored person can see their own daily breakdown. A measurement used to judge
  someone must be visible to them.

### 2.2 `design.md` — V1 construction choices

Recorded here rather than rewriting the design document, which stays the longer-term target.

| Design says | V1 does | Why |
|---|---|---|
| Chunked resumable upload | Single `POST`, digest-verified, idempotent on the client id | ~250 KB on a LAN; retrying whole is simpler than resuming and loses nothing |
| React SPA | Django templates with small vanilla JavaScript | One reviewer; a separate build and API client is unjustified |
| Django 5.1, .NET 8 | Django 5.2 LTS, .NET 10 LTS | 5.1 lost security support Dec 2025; .NET 8 LTS ends Nov 2026 |
| Supervisor-to-device scoping | Omitted; the single administrator sees every device | Nothing to scope with one reviewer. `SupervisorScope` returns when there are several. |
| Perceptual-hash deduplication, bandwidth cap, metered deferral | Omitted | Optimisations for a fleet; ten machines do not need them |

### 2.3 What stays, non-negotiably

These are cheap and they are the integrity of the product. None is deferred.

Visible tray indicator whenever monitoring runs, and the agent exits rather than run without one.
~~Consent recorded before the first capture is accepted.~~ Every screenshot a reviewer opens
writes an access-log row **before** the bytes are sent. Sensitive-application exclusions. ~~A
user-initiated pause with a budget.~~ Automatic deletion after the retention period. No covert
mode, no keylogging, no audio or webcam, no remote control.

Consent is struck as of 2026-10-11 (§2.7) and the pause as of the same day (§2.5); both are in
the constitution's amendment log. They are left visible rather than deleted because this list is
what the product promises, and a promise that was withdrawn should be readable as withdrawn.

---

### 2.5 Second scope cut, 2026-10-11

Three decisions taken at the owner's instruction after using the agent. Each is recorded here
because each overrides something written down, and a reader of the specifications should find a
decision rather than drift.

**No automated tests.** `server/tests/` and `client/Oversee.Agent.Tests/` are deleted, with
pytest, pytest-django, pytest-xdist, pytest-cov, freezegun and factory-boy; the pytest and
coverage configuration; and the xUnit project and its solution entry. Overrides `constitution.md`
P7, which is amended in its own log, and `design.md` §10's test strategy. What survives as
verification is ruff, mypy, `manage.py check`, the migration check, the C# compiler with warnings
as errors, `dotnet format`, and driving a real agent against a real server.

What this costs, stated rather than glossed. The security regressions P7 named — cross-device
write, out-of-scope fetch returning 404, an image served without an access-log row, an
undeletable audit row, secrets in logs — were each pinned by a test and are now pinned by
nothing. The five ImageSharp advisories suppressed per-URL in `Directory.Build.props` were
justified by "this agent never calls a decoder", and `ArchitectureTests` enforced that by reading
the IL; that enforcement is gone, so the suppressions now rest on the claim alone. And the
arithmetic F3 exists for — that a day's categories, uncategorised, unattended and gaps sum to the
elapsed hours — was asserted directly and is now only believed.

**No pause.** The control, `PauseWindow`, `PauseController`, `PauseLedger`, the paused indicator
state, the `Paused` capture verdict and interval kind on the agent, the policy's
`pause_max_minutes` and `pause_daily_budget_minutes`, and the heartbeat's `paused_until` claim are
all removed. Overrides `constitution.md` P4 and §2.3 above, both amended. `IntervalKind.PAUSED`
and the matching suppression reason stay in the server's enums so rows already written still read
back as what they were — deleting a choice that existing data uses makes old data unreadable, not
clean.

**One typed thing, and it is a name.** The tray menu is down to "What is monitored?" and "Change
my name…". The first run offers one window asking who is using the computer, prefilled with the
Windows account; the name travels with enrolment into `Device.registered_username` and appears
beside the hostname on the review pages. It is deliberately not a sign-in — no password, checked
against nothing — and both the window and the review pages say so, because a name presented as
verified when it is not would be worse than no name beside somebody's screenshots.

---

### 2.6 Open enrolment, 2026-10-11

**The enrolment key is removed.** `Organization.enrollment_key_hash`, `set_enrollment_key`,
`hash_enrollment_key`, the `enrollment_key` field on the enrol request, the `enrolmentKey` entry
in `oversee.config.json` and the `ENROLLMENT_KEY_INVALID` error are all gone. Any machine that
can reach the server enrols into its single organization; a server with none, or with more than
one, refuses with `ENROLLMENT_UNAVAILABLE` because there would be nothing left to decide between
them with. Overrides `spec.md` FR-A1 and `design.md` §8's enrolment control.

This is the third time the same control has been loosened — single-use code, then shared key,
now nothing — each time because the owner wanted installing the agent to be copying a folder and
running it, and the immediate cause this time was an agent that would not start because its
configuration file had an empty key. What is now gone is the whole answer to "is this machine
allowed here". On loopback or a trusted LAN of ten known workstations that is a reasonable
trade. On anything routable it is not: a stranger who can reach the server can enrol, accept the
notice on their own behalf, and fill the review pages with a screen nobody asked for, and there
is no longer a test or a key standing in the way. Put it back before this is deployed.

**The name can be changed at any time.** `POST /api/v1/agent/identity` updates
`Device.registered_username` for the calling device and writes a `device.identity_changed` audit
event. The agent reaches it from "Change my name…" in the tray, and the first-run window is now
dismissible — the agent starts whether or not anybody answers, and an unanswered machine reads
as "not given" rather than inventing a name. Null and empty are kept apart in the client: "Not
now" leaves whatever the server has, an empty box clears it, and collapsing the two would make
dismissing the window quietly erase a name somebody set last week.

---

### 2.7 The notice is removed, 2026-10-11

**The agent runs and captures immediately, and shows one window.** `DisclosureWindow`,
`WhatIsMonitoredWindow` and `WhatIsMonitored` are deleted, with the `AwaitingConsent` verdict
and indicator state, `ConsentRecorded`/`ConsentGiven`/`ConsentWithdrawn` on the gate, the
`consent_required` policy flag, `AcceptDisclosureAsync` and the `ShowDisclosure` refusal. The
tray menu is one item, "Register username…", and double-clicking the icon does the same thing.

**The server's gate goes with it**, because otherwise the agent would capture and every upload
would come back 451 for ever. `DeviceMayCapture`, `ConsentView`, `record_consent`,
`consent_is_current`, `StaleDisclosureError`, the `consent_required` command and the
`CONSENT_REQUIRED` error code are gone, and a device is `ACTIVE` the moment it enrols.
`ConsentRecord` is kept and never written again: its rows are the answer to "was this person
told" for the period when they were, and deleting the evidence of a promise that was kept is not
tidying up.

Overrides `constitution.md` P1, which is amended and narrowed — the indicator survives, so a
person can still see *that* they are watched, but nothing now tells them what is taken, how
often, how long it is kept, or who can see it, and they are never asked. That is the difference
between monitoring somebody is aware of and monitoring they merely cannot hide from. Also
overrides `spec.md` FR-C1 and the transparency half of the §2.3 list above.

The constitution's amendment rules require a recorded legal review for any change touching P1.
This change has none. Consent and prior notice are a legal requirement for workplace monitoring
in several jurisdictions, so that review is the thing to get before this runs on a machine
belonging to anybody but its owner.

---

### 2.8 Four rules from the owner, 2026-10-11

**Capture never skips.** The interval is a floor, not a target: every minute produces a
record, a picture where there is one and a row naming the reason where there is not. An
unreadable foreground no longer stops the capture — the agent attempts it and only records a
reason if nothing usable comes back. Amends `spec.md` FR-P1, FR-P3 and FR-P5.

Idle stops nothing. `idle_threshold_seconds` now only labels time, which is what the code
already did: the capture path never consulted it, while the field's own help text claimed
capture stopped. The written rule now matches the shipped behaviour.

**A locked screen cannot be photographed, and that is an OS limit rather than a decision.** A
process in the user's session cannot capture the Windows lock screen: when the workstation
locks, the secure desktop becomes the input desktop, `GetForegroundWindow` returns 0 and
`OpenInputDesktop` is refused — both observed on the owner's machine on 2026-10-11 — and a
grab from the user session returns black. A locked machine therefore appears as an unbroken
run of one-minute records reasoned `locked`, never as a gap. Producing actual pictures would
need the agent to run as a SYSTEM service able to switch desktops, which is a different
architecture and nobody has decided to build it.

**Offline is not an interruption.** Already true and now written as a rule: an unreachable
server never stops capture, the spool keeps everything, and the uploader drains it oldest
first when the server returns. Only the spool quota may discard, and a discard reports a
`CaptureGap` naming the window and the count.

**The machine's name is write-once.** The agent asks once at first run and can never change
it; a repeat of the same name converges, a different one is refused with `permission_denied`
and audited. Only an administrator can change it, in the admin site. The tray menu is gone
with it — its one item could no longer do anything, and a menu that cannot act is worse than
none. The icon and its tooltip remain, which is all that is left of the agent's visibility to
the person it watches.

**Categories, revised the same day.** The first set took the owner's examples literally —
Code, Job bidding, Learning, Chatting, Gaming, Googling or AI — and the last of those named a
tool rather than an activity, which can never answer "what was this person doing". Replaced
with seven named for the activity, plus Uncategorised: Development, Job marketplaces,
Training, Communication, Design, Entertainment, Research. Research is checked last because it
catches the rest of the browser. `spec.md` FR-T4 carries the table and the three limits.

### 2.9 Screenshot classification, 2026-10-17

`spec.md` §3 excluded "inference from screenshot pixels" outright: no OCR, no vision model, no
classification of image content. The owner decided to bring the screen classifier in
(`server/ai`, already running on AWS), so its results can be stored on the server. The exclusion
is narrowed, not removed, and the new section `spec.md` §5.10 (`FR-K1`–`FR-K4`) says exactly what
is allowed.

What is allowed: each image carries one classification — scores across six content categories,
the top one, the model and the time — delivered by the AWS pipeline to one token-protected
endpoint. What still holds, as the owner's two conditions: a classification is always shown as a
labelled guess with its scores (FR-K2), and it never measures work — no FR-T category, summary,
total or automated action is computed from it (FR-K3). OCR and every other inference from pixels
stay excluded.

**What is given up.** The §3 reasoning was that a guess nobody can inspect has no place in a
record used to judge someone. Showing the scores keeps it inspectable, and FR-K3 keeps it out of
the judging, but a supervisor will still read a guess about somebody's screen, and nothing stops a
person drawing conclusions from it. The monitored person is not told: the notice that would have
said so was removed on 2026-10-11 (§2.7). Each original also leaves the server for an S3 bucket
in the same AWS account, and is deleted there once classified (`server/ai` FR-A13). Constitution
P1's list of non-goals does not name this one, so the constitution does not require a legal
review for it; the review already owed for the 2026-10-11 P1 change should cover it before the
agent runs on anybody else's machine.

---

### 2.10 The classifier becomes the measure, 2026-10-19

The owner decided that the review pages should show the screen classifier's guesses instead of
the categories the `FR-T` rules produce, and should chart the day as a split across the
classifier's six content categories. `spec.md` FR-K3 forbade exactly this and was P0, so it is
rewritten rather than worked around, and FR-K2, FR-T2 and the §3 exclusion note are amended to
match.

The owner's reason, in their words: the rules read the window title, and a title says what a tab
called itself rather than what the person was doing, so the picture is the better evidence of the
two. A picture's headline answer is its top category alone — `code` 0.60 with `other` 0.30 reads
as code — because a supervisor wants one word per screenshot, not a distribution.

What still holds: nothing in the system acts on a classification, automated disciplinary action
stays excluded, figures built from guesses say so, and an unclassified picture is counted as
unclassified rather than defaulted into a category.

**What is given up.** Four things, and they are the reasons FR-K3 existed.

A figure on the dashboard is now only as good as the model. The old test for FR-K3 was that
deleting every classification changed no number on the page; after this, deleting them empties
the page, and re-scoring with a different model can change what a day appears to have been spent
on. Nobody is told when the model changes.

A wrong answer can no longer be corrected. `FR-T2`'s whole point was that an administrator who
disagreed with a category edited a rule and the answer changed. A disagreement with the
classifier can only be answered by re-scoring, which needs the pipeline and a different model.
The rules are kept in the database and the admin pages so this is reversible, but they no longer
reach the screen.

The numbers are approximate in a way the old ones were not. `FR-T1` reported closed intervals
that summed to elapsed wall-clock time. The classifier labels single pictures taken every few
minutes, so minutes per category are the count of pictures multiplied by the capture interval.
A screen that changed between two captures is invisible to it.

A confident guess and a coin toss look the same. The charts carry top categories, so `code` at
0.99 and `code` at 0.26 are one slice of the same colour. The scores of a single picture stay
reachable on that picture, which is the only place the uncertainty survives.

The monitored person is not told any of this. The notice that would have carried it was removed
on 2026-10-11 (§2.7), and what a supervisor now reads about somebody's day is a model's opinion
of their screens.

**Later the same day**, the owner removed the two explanatory lines under the charts: the one
saying the figures were automatic guesses from the pictures, and the one saying the minutes were
approximate. The legend naming the band's colours went with them. So the charts now present
guessed categories and estimated minutes as plain figures. The only place left that says any of
it is a guess is the hover text on a single picture, which also still shows that picture's scores.
`spec.md` FR-K2 is amended again to match.

### 2.11 The day panel is removed, 2026-12-11

The owner removed the panel at the top of one machine's screenshots page, the one under the
Person picker. It held the person's name and the date, the time spent "in a foreground
application", the screenshot count, the per-hour band, and the split by category with its
minutes. The page now opens straight onto the screenshots.

Only the template changed (`apps/review/templates/review/screenshots.html`). The view and
`contactsheet.py` still compute the panel's figures, which nothing now shows; removing that code
is a separate step.

**What is given up.** The page no longer shows a day's summary in one place, so the category
split from §2.10 is not on this page any more. It also no longer says that its times are on the
watched machine's clock, or how many moments a rule held back.

### 2.12 Screenshots sit in fixed time slots, 2026-12-11

Each hour on the screenshots page used to list its screenshots newest first, so every new
screenshot pushed all the others one place along. Now each hour is a fixed grid of slots, one per
capture interval of the machine (twelve at five minutes), and each screenshot sits in the slot its
time falls in. Empty slots are drawn as faint boxes with their time. The grid fills from the
bottom-right corner, right to left and then upward, and the hours still run newest first down the
page. A new screenshot fills its own waiting slot, and nothing else moves.

The agent varies its timing on purpose, so two screenshots can fall in one slot. The later one
then takes the next free slot, and slots always stay in time order. An hour that holds more
screenshots than slots, from a time the interval was shorter, grows extra slots rather than
dropping any. A screenshot that belongs to an hour on this page but sits on another page of
thumbnails is shown as "On another page", so a page break cannot look like a gap.

Every slot on the page is the same width, four to a row, so twelve slots make three even rows.
Each slot is as many screens wide as the machine has displays (its enrolled display count, or its
widest moment if that is more). A two-screen picture shares its slot; a locked moment or an empty
slot is one box as wide as both. Without this, a locked moment was half the width of a picture and
the rows did not line up.

A row of four slots with nothing recorded in it is left out, so a quiet hour does not fill the
page with empty boxes. A row with even one recorded moment is kept whole, empty slots included,
so every screenshot stays in its place. A locked or held-back moment counts as recorded, because
hiding it would look like the agent was off. The cost is one kind of movement: when the first
screenshot of a hidden row arrives, that row appears and the hour grows by a row.

The full-size viewer now steps through screenshots in time order, oldest first, because page
order is no longer time order. The right arrow now means later; it used to mean older. (On the
page itself, later is to the left within a row, because rows fill right to left.)

---

### 2.4 Scope cut, 2026-10-10

Three decisions, taken after the first end-to-end run, because the build had acquired machinery
that a deployment of ten workstations and one administrator does not need. What each overrides is
named so nobody later reads a specification and thinks the code drifted from it by accident.

**No continuous integration.** `.github/workflows` is deleted. This repository is not pushed
anywhere and there are no pull requests to block. The gates themselves survive unchanged — ruff,
mypy, `dotnet format`, both test suites and the contract drift check — but they run before a
commit rather than on a runner. Overrides `constitution.md` §"non-skippable CI gates",
`design.md` §11 and `tasks.md` T-040, T-220 and T-510, each of which says CI where it should now
say "before each commit".

**SQLite is the database.** The PostgreSQL migration is dropped rather than deferred. Ten agents
writing roughly one row a minute is nowhere near what SQLite handles in WAL mode, and the
`design.md` §12 entry that calls SQLite a proof-of-concept shortcut no longer applies. The
interface it sits behind stays, so the decision is reversible if a second organisation ever shares
a server.

**One device token.** Rotation and reuse detection go, in C2. The reasoning and the accepted
trade-off are recorded on that step. Revocation, the audit trail, and DPAPI storage stay, because
those are what make a long-lived token defensible rather than careless.

Nothing in §2.3 is touched by any of this.

---

## 3. V1 architecture

### 3.1 Shape

```
Windows workstation                     Django server
┌──────────────────────────┐            ┌─────────────────────────────────────┐
│ Tray shell (WPF)         │            │ /api/v1/agent/*   device JWT        │
│ Capture → WebP           │  HTTPS     │   enroll, policy, consent,          │
│ Foreground sampler       │ ─────────► │   captures, live-frame, events,     │
│ SQLite spool             │  single    │   heartbeat                         │
│ Uploader (retry)         │  POST      │                                     │
│ Live frame sender        │            │ /dashboard/*      session + admin   │
└──────────────────────────┘            │   live wall, device day, viewer,    │
                                        │   daily report                      │
                                        │ /admin/           configuration     │
                                        │ SQLite + MEDIA_ROOT                 │
                                        └─────────────────────────────────────┘
```

### 3.2 New data model

New app `captures`:

- `ImageAsset` — content-addressed by SHA-256: bytes on disk, dimensions, thumbnail path, refcount.
- `CaptureGroup` — one capture instant: client UUIDv7 as primary key, device, captured and received
  times, device timezone, reason, foreground process and title, suppression reason.
- `Screenshot` — one image for one display within a group.
- `LiveFrame` — exactly one row per device, overwritten. Never retained, never part of history.
- `AccessLog` — who opened which image, written before the bytes are served.

New app `activity`:

- `ActivityInterval` — device, kind (`foreground`, `idle`, `locked`), process, window title, start
  and end. Sent as intervals, not samples, so a day is a few hundred rows rather than thousands.
- `ActivityCategory` — organization, name, colour, `counts_as_idle` flag.
- `CategoryRule` — category, match type (`process` or `title_regex`), pattern, priority.
- `DailySummary` — device, date, category, seconds, computed at.

In `devices`:

- `ConsentRecord` — device, policy version, acknowledged time, disclosure digest, agent version.

### 3.3 Two capture streams

| | Live frame | Retained capture |
|---|---|---|
| Interval | 15s | 60s |
| Size | 960px long edge, quality 45 (~40 KB) | 1920px, quality 70 (~250 KB) |
| Storage | one row per device, overwritten | kept until retention expiry |
| Purpose | the live wall | history, timeline, evidence |

Ten devices at an eight-hour day: about 4,800 retained captures, roughly 1.2 GB per day, about
20 GB held under a 30-day retention. The live stream adds nothing to that, because each frame
replaces the last.

---

## 4. Milestones

- **A — Django ingestion and data model.** V01–V09. Done. An automated fake agent enrols,
  consents, uploads, and it is stored.
- **B — C# agent and secure upload.** V10–V16. Done. A real workstation does the same.
- **Cleanup.** C1–C3. Remove what this deployment does not need, before building on it.
- **Features.** F1–F4. Sign in, live wall, timeline, time summary, retention, setup guide.

**First acceptance test, after V16: met on 2026-10-09.** A Windows agent enrolled, consented, and
a screenshot of its screen is in the database under the right device. The dashboard half of that
sentence arrives with F2.

---

## 5. Steps

Each step is one commit. Format: objective, files, dependencies, implementation notes, tests,
acceptance.

### Milestone A — Django ingestion and data model

---

#### V01 · Commit and wire device authentication
**Objective** Get the uncommitted device auth into history and make it usable by views.
**Files** `server/apps/devices/auth.py`, `server/apps/devices/permissions.py` (new),
`server/tests/test_device_auth.py`, `server/tests/test_device_permissions.py` (new).
**Depends on** nothing.
**Implementation** Commit the existing file unchanged. Add `IsEnrolledDevice`: requires
`request.device`, refuses `revoked` with `device_revoked` and `decommissioned`, allows
`pending_consent` and `active`. Add `RequiresConsentedDevice` for ingest endpoints, refusing with
`consent_required` (451) when the device has no consent record for its current policy version.
Authentication is attached per-view, never as a global default, so no view can accidentally accept
a device token.
**Tests** `uv run pytest`, `ruff`, `mypy`.
**Acceptance** A revoked device's request is refused with code `device_revoked`; a device with no
consent is refused from ingest with `consent_required` but allowed to fetch policy.

---

#### V02 · Cross-device write guard
**Objective** Make it impossible for one agent to write another device's data.
**Files** `server/apps/devices/mixins.py` (new), `server/tests/test_device_scoping.py` (new).
**Depends on** V01.
**Implementation** `DeviceScopedSerializer` takes the device from `request.device` only. A payload
containing any device identifier is rejected with `cross_device_write` (403) and an audit event,
rather than ignored — a client sending one is either broken or probing, and both are worth knowing.
**Tests** `uv run pytest -k scoping`, full suite.
**Acceptance** `test_cross_device_write_rejected` passes: device A's token sending device B's id
gets 403 `cross_device_write` and an audit row exists.

---

#### V03 · Admin configuration screens
**Objective** Let an administrator run the system without a shell. Required by the acceptance test.
**Files** `server/apps/org/admin.py`, `server/apps/accounts/admin.py`,
`server/apps/devices/admin.py`, `server/apps/audit/admin.py`, `server/tests/test_admin.py` (new).
**Depends on** nothing.
**Implementation** Organization and policy admin with a clone-to-new-version action; enrolment
token admin showing the plaintext exactly once in a post-save message; device admin with revoke and
decommission actions and roster columns; audit and access log registered strictly read-only with
add, change and delete permissions all false. `Screenshot` is deliberately **not** registered: the
admin site must not become an unaudited way to view images.
**Tests** Admin smoke tests per model; a test asserting no admin route serves image bytes.
**Acceptance** An administrator creates an organization, a policy and a token through the browser
and sees the token value once.

---

#### V04 · Capture models, image store, access log
**Objective** Somewhere to put a screenshot, and the record of who looks at it.
**Files** `server/apps/captures/` (new app: models, migration), `server/apps/common/blobstore.py`
(new), `server/tests/test_capture_models.py`, `server/tests/test_blobstore.py` (new).
**Depends on** nothing.
**Implementation** Models per §3.2. `BlobStore` interface plus a local filesystem implementation,
content-addressed with two-level fan-out, promoting a temporary file into place with a single
atomic rename. Paths are derived only from a validated 64-character hex digest, so no
client-supplied string reaches the filesystem. `AccessLog` is a separate model from `AuditEvent`
because it is high-volume and queried differently.
**Tests** Index presence; atomic promotion; a non-hex digest is refused; refcount behaviour.
**Acceptance** A blob can be stored and read back; a traversal attempt raises.

---

#### V05 · Consent record and endpoint
**Objective** Satisfy the gate that currently blocks every upload.
**Files** `server/apps/devices/models.py`, `server/apps/devices/serializers.py` (new),
`server/apps/devices/views.py` (new), `server/apps/devices/urls.py` (new),
`server/tests/test_consent.py` (new).
**Depends on** V01.
**Implementation** `ConsentRecord` storing the device, the acknowledged policy version, the
disclosure digest, the local and UTC times, the agent version and the source address.
`POST /api/v1/agent/consent` records it and moves the device from `pending_consent` to `active`.
Append-only: a new policy version needs a new acknowledgement.
**Tests** Consent moves the device to active; ingest is refused before it and allowed after; a
digest that does not match the current policy's disclosure is rejected.
**Acceptance** A newly enrolled device cannot upload, consents, and then can.

---

#### V06 · Enrol and policy endpoints
**Objective** Let an agent join and learn its rules.
**Files** `server/apps/devices/views.py`, `serializers.py`, `urls.py`,
`server/apps/org/views.py` (new), `server/tests/test_agent_endpoints.py` (new).
**Depends on** V01, V05.
**Implementation** `POST /api/v1/agent/enroll` — unauthenticated, throttled per address, calls the
existing `consume_token`, returns the device id, token pair and policy. Each of the four refusals
maps to its own error code. `GET /api/v1/agent/policy` returns the policy document with an `ETag`,
answering 304 when unchanged, and records `policy_version_applied`.
**Tests** Each enrolment failure returns its distinct code; policy returns 304 on revalidation.
**Acceptance** A fake agent enrols with a token created in the admin and receives a usable token.

---

#### V07 · Capture upload endpoint
**Objective** Accept a screenshot and store it.
**Files** `server/apps/captures/{serializers,views,urls,services}.py`,
`server/tests/test_capture_upload.py` (new).
**Depends on** V02, V04, V05.
**Implementation** `POST /api/v1/agent/captures` as multipart: the client group UUIDv7, captured
time, reason, foreground process and title, display index, declared SHA-256, and the image. The
server verifies the digest, validates the image with Pillow under a decompression-bomb guard,
re-encodes the thumbnail itself, promotes the blob, and commits the rows in one transaction. The
group id makes a retry idempotent: the same id returns 200 with the existing record rather than a
second row. Rejects an image over the policy's size limit, a timestamp more than 24 hours ahead,
and a device whose status forbids capture.
**Tests** Digest mismatch is refused; the same id twice creates one row; an oversized image is
refused; bytes land where the asset says.
**Acceptance** A fake agent uploads a PNG and both the row and the file exist.

---

#### V08 · Live frame endpoint
**Objective** The stream behind the live wall, without the storage cost.
**Files** `server/apps/captures/{models,views,serializers}.py`,
`server/tests/test_live_frame.py` (new).
**Depends on** V07.
**Implementation** `PUT /api/v1/agent/live-frame` stores one small frame per device, replacing the
previous one and deleting its file. Never retained, never shown in history, and still access-logged
when viewed, because it is a picture of somebody's screen.
**Tests** A second frame replaces the first and removes the old file; a live frame does not appear
in capture history.
**Acceptance** Repeated uploads leave exactly one row and one file per device.

---

#### V09 · Activity intervals, heartbeat, and a fake agent harness
**Objective** The data categorisation needs, plus liveness, plus a way to drive all of it.
**Files** `server/apps/activity/` (new app), `server/apps/devices/views.py`,
`server/tests/fake_agent.py` (new), `server/tests/test_activity_ingest.py`,
`server/tests/test_heartbeat.py` (new).
**Depends on** V07.
**Implementation** `POST /api/v1/agent/events` accepts a batch of activity intervals, idempotent on
a client interval id. `POST /api/v1/agent/heartbeat` reports agent version, spool depth and pause
state, and returns pending commands such as `device_revoked`. The harness performs a full enrol,
consent, upload, interval and heartbeat cycle and is reused by every later test and by the
acceptance script.
**Tests** Replayed batches add no duplicates; a silent device reads offline; the harness drives the
whole surface.
**Acceptance** Milestone A complete: the harness enrols, consents, uploads and is visible in the
database.

---

### Milestone B — C# agent and secure upload

---

#### V10 · OpenAPI schema and generated client
**Objective** One contract, generated, never hand-written.
**Files** `server/oversee/urls.py`, `server/openapi/schema.json` (new),
`client/Oversee.Api/`, `.github/workflows/contract.yml` (new).
**Depends on** V09.
**Implementation** Publish the schema route, commit the schema, generate the C# client, and add a
CI job that fails when the committed schema and the live one differ.
**Tests** Schema generates; drift check fails on a deliberate change.
**Acceptance** `Oversee.Api` compiles against the real contract.

---

#### V11 · Screen capture and encoding
**Objective** Get pixels off the screen.
**Files** `client/Oversee.Core/Capture/{IScreenSource,WgcScreenSource,BitBltScreenSource,WebPEncoder}.cs`,
`client/Oversee.Agent.Tests/Fakes/FakeScreenSource.cs`, tests.
**Depends on** nothing.
**Implementation** BitBlt capture behind an `IScreenSource` seam, per-monitor DPI awareness, one
image per display, a `ScreenSourceSelector` that picks the best available path. A capture that comes
back black or empty is discarded rather than uploaded.

**Amended 2026-10-09.** Windows.Graphics.Capture was deferred to V16b. It needs the target framework
raised to `net10.0-windows10.0.26100.0` plus roughly 500 lines of D3D11 COM interop that no unit test
can cover, and the end-to-end loop does not depend on it. BitBlt is implemented and verified against
a real screen; the selector makes WGC a drop-in behind the same interface.
**Tests** Two displays at mixed scaling produce correct sizes; a 1080p frame encodes under 250 KB;
the fake source drives the pipeline headless.
**Acceptance** `dotnet test` green with no desktop session required.

---

#### V12 · Foreground sampling and idle detection
**Objective** The observation that categorisation is built from.
**Files** `client/Oversee.Core/Activity/{ForegroundWatcher,IdleDetector,SessionWatcher,IntervalBuilder}.cs`, tests.
**Depends on** V11.
**Implementation** Watch foreground window changes, input idleness and session lock. Emit closed
intervals rather than samples. An interval is attributed to exactly one state, and a locked or
disconnected session produces a `locked` interval rather than a gap.
**Tests** Under the fake clock: an app switch closes one interval and opens another; six idle
minutes produce an idle interval of the right length.
**Acceptance** A scripted hour produces intervals whose durations sum to that hour.

---

#### V13 · Durable spool
**Objective** Lose nothing when the network or the process goes away.
**Files** `client/Oversee.Core/Spool/{SpoolStore,SpoolQuota}.cs`, tests.
**Depends on** V11.
**Implementation** SQLite plus image files. Write the file, then the row, then flush. A capture is
spooled before any network call. At the size cap the oldest unsent captures are dropped and the
drop is recorded, so the timeline shows an explained gap rather than silence.
**Tests** Forty unsent captures survive a killed process; at quota the oldest go first and an
overflow record exists.
**Acceptance** Kill and restart loses nothing.

---

#### V14 · Enrolment, credential storage, policy polling
**Objective** Let the agent join and stay current.
**Files** `client/Oversee.Core/{Security/DpapiCredentialStore,Security/TokenManager,Policy/PolicyClient}.cs`,
`client/Oversee.Agent/Views/EnrollmentWindow.xaml`, tests.
**Depends on** V10.
**Implementation** Credentials under DPAPI at machine scope with a restrictive ACL. Refresh on 401,
single-flight. Poll policy with the `ETag`, cache the last known good copy for offline use, and
never widen limits beyond the last policy the server actually served. Enrolment UI maps each
refusal to its own message.
**Tests** Credentials round-trip; no token-shaped string reaches any log; an offline start uses the
cached policy.
**Acceptance** A real agent enrols against the running server.

---

#### V15 · Tray indicator, disclosure gate, pause
**Objective** The transparency the product stands on.
**Files** `client/Oversee.Agent/Tray/TrayIconController.cs`,
`client/Oversee.Agent/Views/{DisclosureWindow,PauseWindow,WhatIsMonitoredWindow}.xaml`, tests.
**Depends on** V14.
**Implementation** A tray icon in a recording state whenever monitoring runs; the agent terminates
if the icon cannot be created. A non-dismissable disclosure on first run, posted to the consent
endpoint before any capture. A pause dialog with reason, countdown and remaining budget.
**Tests** No spool entry can exist before a consent record; a forced icon failure terminates the
agent before capturing.
**Acceptance** Starting a fresh agent shows the disclosure and captures nothing until accepted.

---

#### V16 · Capture worker, uploader, live frame sender — **first acceptance test**
**Objective** Close the loop.
**Files** `client/Oversee.Core/Workers/{CaptureWorker,UploadWorker,TelemetryWorker}.cs`,
`client/Oversee.Core/Upload/{CaptureUploader,BackoffPolicy}.cs`, tests.
**Depends on** V13, V15.
**Implementation** Capture on interval with jitter and on significant activity change, gated by
consent, pause, idle and blocklist. Upload oldest first with exponential backoff and jitter,
deleting the spool entry only after a 2xx. Send a live frame on its own shorter interval, dropped
rather than queued when it fails, because a stale live frame is worth nothing.
**Tests** Full agent test suite; a scripted offline period then reconnection loses nothing.
**Acceptance** **A Windows agent enrols, consents, uploads a screenshot, and it is visible in the
database under the right device.** Met on 2026-10-09, and again on 2026-10-10 after C1, by a
PowerShell harness that ran the real server on loopback, drove the agent through both of its
first-run windows with UI Automation, and read the screenshot back out of the database. That
harness is gone — see C1 — and the loop is now run by hand with two management commands. The
dashboard half of the milestone statement in section 4 arrives with F2.

---

### Cleanup — simplify before building more

**Decided 2026-10-10.** The project had grown machinery it does not need for one administrator
watching ten workstations: two-token authentication with rotation, a PostgreSQL migration, and
continuous integration for a repository that is never pushed. Section 2.4 records what that
overrides.

---

#### C1 · Strip what is not used
**Objective** Remove the parts that cost attention and buy nothing here.
**Files** `.github/` (deleted), `client/Oversee.Core/Hosting/AgentConfiguration.cs` (new),
`client/Oversee.Agent/oversee.config.json` (new), `client/Oversee.Agent/Views/EnrollmentWindow.*`,
`client/Oversee.Agent/App.xaml.cs`, `scripts/` (deleted),
`server/apps/devices/management/commands/issue_code.py` (new),
`server/apps/captures/management/commands/watch_captures.py` (new), `specs/plan.md`.
**Implementation** Delete the three CI workflows; the tests stay and run before each commit.
Drop the PostgreSQL step — SQLite is the database, not a shortcut. The agent reads its server
address from `oversee.config.json` beside the executable, so the setup window asks only for the
enrolment code. An agent whose stored credentials name a different server refuses to run rather
than quietly re-pointing itself.
**Tests** Configuration loading: missing, malformed, blank, plain HTTP to a real host, loopback.
The two commands: a first run leaves a machine able to enrol, a second reuses the organisation,
the code is one the agent will accept, the plaintext is not stored, a suppressed moment is
described rather than skipped.
**Acceptance** The end-to-end loop still works: `issue_code`, start the agent, type the code,
accept the notice, and `watch_captures` prints the screenshots arriving.

---

#### C2 · One device token instead of two
**Objective** Remove the largest piece of complexity in the agent.
**Files** `server/apps/devices/{models,services,auth,views,urls}.py`,
`client/Oversee.Core/Security/*`, `client/Oversee.Core/Upload/*`, tests on both sides.
**Depends on** C1.
**Implementation** One long-lived device token issued at enrolment, still protected by machine
DPAPI with a restrictive ACL, still revocable from the server. Drop the refresh endpoint, rotation,
reuse detection, the single-flight refresh gate and the 401-retry path.
**Trade-off, accepted deliberately:** a stolen token works until it is revoked, where a rotating
credential would also reveal the theft. For ten company-owned machines with one administrator who
can revoke, that is worth the simplicity. Revocation and the audit trail stay — those are what
make it acceptable.
**Tests** Enrol, call an endpoint, revoke, be refused. Reduced from ~90 cases to ~25.
**Acceptance** The acceptance script passes with no refresh traffic on the wire.

---

#### C3 · Make the suites fast
**Objective** Stop waiting ninety seconds to find out whether a change is sound.
**Files** `server/pyproject.toml`, `server/tests/test_capture_models.py`,
`client/Oversee.Core/Spool/{SpoolSchema,SpoolStore}.cs`, client test files.
**Depends on** C2.

**Amended 2026-10-10, before doing it.** This step was written as "cut roughly a third of the
tests", on the assumption that a suite of 1,227 cases must be padded. Reading them before cutting
showed that assumption was wrong: the admin tests guard the rule that no image model is registered,
the model tests carry database constraints no endpoint test reaches, and most of the rest encode a
decision somebody would otherwise have to rediscover. Deleting a third would have removed
guarantees, which is the opposite of the goal.

Measuring instead found the real cost. The server suite spent 50 seconds on 862 tests with no
test slower than 0.67s — fixed per-test database setup, so the fix is parallelism, not fewer
tests. The client suite spent 480 processor-seconds, and 400 of them were `synchronous = FULL`
fsyncs in spool and worker tests that are not about durability at all.

**Implementation** Run the server suite across eight workers. Give the spool a durability setting,
defaulting to FULL as the agent uses it, and let the tests that are about query behaviour rather
than about surviving lost power use the relaxed one — with the durability test still opening a
default store and asserting FULL is really in force. Delete the eleven live-frame model tests that
`test_live_frame.py` already covers through the real endpoint.

**Tests** Both suites, unchanged in what they guarantee.
**Acceptance** Server 50s → 20s, client 48s → 25s, with no guarantee removed.

---

### Features — the product to actually use

**Reordered 2026-10-10.** The ask is to see the screenshots arriving from a workstation, so that
is F1 on its own and everything else waits behind it. Sign-in is not a step: Django's auth and
sessions are already installed and the role predicates already exist, so it is `@login_required`
and a role check on each page rather than something to build.

---

#### F1 · See the screenshots
**Objective** Open a browser and look at what a workstation has sent.
**Files** `server/apps/review/` (new: views, urls, templates), `server/oversee/urls.py`,
`server/oversee/settings/base.py` (login route and redirect).
**Depends on** C4.
**Implementation** Three pages, no more. A device list: hostname, status, when it last checked
in, how many captures it has sent. A day view for one device: its screenshots as thumbnails in
time order. And the image itself, full size.

Images are served by a view, never from the filesystem. The view checks the signed-in person,
writes an `AccessLog` row, and only then sends the bytes — in that order, because a row written
afterwards is a row that a crash or an early return can skip
(`specs/constitution.md` P2).

Suppressed moments and gaps appear as labelled markers rather than being left out, so a quiet
hour reads as "a rule applied" or "the agent was not running" instead of as nothing at all.

**Tests** An image served without an access-log row is a failing test. A signed-out request is
redirected, not served. A device from another organization is a 404 rather than a 403, because
telling a stranger that a device exists is already telling them something.
**Acceptance** Sign in, click a device, see today's screenshots from this workstation, open one
full size, and find that view in the access log with your name and the time on it.

---

#### F1a · Install and run, nothing typed — and charts per device
**Objective** Two things the owner asked for after using F1: the agent should need nothing typed
at it, and a device's page should show shape as well as pictures.
**Files** `server/apps/org/{models,services}.py` and its migration, `server/apps/devices/
{models,services,admin}.py` and its migration, `server/apps/org/management/commands/setup.py`
(new), `server/apps/review/{views.py,templates}`, `server/oversee/urls.py`,
`client/Oversee.Core/Hosting/AgentConfiguration.cs`, `client/Oversee.Agent/App.xaml.cs`.
**Depends on** F1.
**Implementation** The per-device enrolment code is replaced by one shared key per organization,
stored as a SHA-256 digest and printed once by `manage.py setup`. The key goes in
`oversee.config.json` beside the agent's executable, so the agent enrols itself on first run and
`EnrollmentWindow` is deleted. A machine whose fingerprint is already known is re-enrolled rather
than refused, keeping its history and its policy, because reinstalling the agent on the same
workstation is an ordinary event and not a security decision.

`manage.py setup` makes the organization, an active policy, the login and — the step that is easy
to miss through the admin and silently leaves you looking at an empty list — the Oversee profile
for that account. It takes the administrator role deliberately: the role drives `is_staff`, so a
supervisor profile on your only account would close `/admin/` behind you.

The charts are two summaries of rows the agent already sends, drawn with plain elements and no
charting library. Captures per hour has twenty-four bars whatever happened, and time by
application sums the intervals longest first. Idle, locked and paused time is named rather than
dropped, so the figures add up to the day rather than to a flattering part of it. Nothing here
scores anybody; categories and the rules behind them are F3.

The server root redirects to the review pages, since those are the product as far as a supervisor
is concerned.

**Tests** The key is stored only as a digest and is not recoverable from the row. Running `setup`
twice rotates the key and duplicates nothing. A known fingerprint keeps its device row and its
history. Every hour has a bar on a day with one capture. Idle and locked time appears by name.
Yesterday's intervals do not count towards today.
**Acceptance** A fresh checkout: `manage.py setup`, paste two lines into `oversee.config.json`,
start the agent, and screenshots and both charts appear on that device's page with nothing typed
into the agent.

---

#### F2 · The live wall
**Objective** See what is on each screen now, rather than what was on it earlier.
**Depends on** F1.
**Implementation** One tile per device showing its newest live frame, refreshed on a timer. A
device that has gone quiet shows that it has gone quiet; it never keeps showing a stale frame as
though it were current.
A stale frame is a 404 from the image route as well as an absent picture on the page, so the
product has one answer to "is this current" and a typed URL cannot produce a stale screen with
no context around it. Why there is no picture is written out — never enrolled, waiting for
consent, revoked, or stopped reporting — because an empty rectangle means all of those at once.

**Amendment, 2026-10-11.** Watching is logged by the minute rather than by the frame. A tile
refreshes every fifteen seconds for as long as the page is open, so a row per fetch would write
a few thousand identical rows a day per machine and bury the deliberate views F1 records. A row
now means "this person was watching this machine during this minute", per watcher. Nothing is
given up by it: you cannot watch a minute without producing a row, the run of rows still shows
how long somebody watched and when they stopped, and four rows reading 10:00:00, 10:00:15,
10:00:30 and 10:00:45 answer no question that one row reading 10:00:00 does not
(`specs/constitution.md` P2).

**Tests** A frame older than its staleness window renders as quiet, not as a picture, and the
image route refuses it. A minute of watching is one row; a second minute is a second row; two
people watching are two records.
**Acceptance** A running agent appears on the wall within one live-frame interval, and
disappears from "current" when it is stopped.

---

#### F3 · Activity timeline and the daily summary
**Objective** "Three hours coding, four hours gaming, three hours nothing."
**Depends on** F2.
**Implementation** Categories an administrator edits — a name, a colour, and a list of process
and title patterns — applied to the intervals the agent already reports. Rule-based and
visible: no scoring, no inference, and the rule that matched is shown next to the time it
claimed. Time that matches no rule is "uncategorised" and time with no agent data is "no data";
neither is folded into anything else.
Rules are globs rather than regular expressions, and that is a decision about who writes them:
`chrome.exe` matches that application and nothing else, `*invoice*` matches any window whose
title mentions it, and an administrator can predict both. Matching ignores case, because window
titles are not consistent about it. The first matching rule wins, in the administrator's own
order — not "most specific", which needs a definition of specific that nobody writing a rule
would guess.

Idle, locked and paused time is never categorised at all. "Not at the keyboard" is an
observation, and putting it in a bucket with a name would make it a verdict, so a rule matching
everything still cannot swallow it.

**Addition, 2026-10-11.** `manage.py setup` writes a starting set of five categories when an
organization has none, because a day that reads "eight hours uncategorised" teaches nobody what
a rule is for. Written once only: running setup again never restores a category somebody
deleted or overwrites a rule they edited, since the whole point is that these belong to the
administrator.

**Tests** The day's categories plus uncategorised plus unattended plus gaps sum to the elapsed
hours exactly, including across midnight and on a day still in progress. A rule matching
everything does not claim idle time. One organization's rules do not describe another's device.
**Acceptance** A worked day adds up, and changing a rule changes the summary and says which rule
did it.

---

#### F4 · Retention and a setup guide
**Objective** Old screenshots go, and somebody else can install this.
**Depends on** F3.
**Implementation** A management command that deletes captures past the policy's retention and
unlinks blobs nothing references any more, recording what it deleted. One page on installing the
server on a LAN machine with HTTPS, installing the agent, and issuing enrolment codes.
**Tests** A capture a day past retention goes; one a day inside it stays; a blob shared by two
captures survives until both do.
**Acceptance** Running the command twice is harmless, and the guide works on a machine that has
never seen the project.

#### F5 · Store classification results
**Objective** The classifier's results reach the server and are kept with each image
(`spec.md` §5.10, §2.9 above).
**Depends on** The AWS pipeline in `server/ai` (its tasks A-23 and A-24).
**Implementation** Classification fields on `ImageAsset` and a migration; `POST
/api/v1/classifier/results` checking a shared token from the environment, matching by `sha256`,
working out the top category from the scores, and answering within 5 seconds as FR-K4 lists. No
review page shows it yet; showing it, labelled as FR-K2 requires, is a later step.
**Acceptance** Against the deployed server: a result posted with the token is saved on the
right image; a wrong token gets `401` and saves nothing; a repeat saves the same values; a result
for an unknown image gets `2xx`. Then the EventBridge Pipe delivers real results and the results
queue stays empty.

#### F6 · Rejoin when the server forgets the device
**Objective** An agent whose token the server no longer knows — the Render demo forgets every
device on each restart (`design.md` §12) — enrols again by itself instead of retrying the dead
token for ever.
**Depends on** F1a (open enrolment).
**Implementation** Startup already discards rejected credentials and enrols once. While running,
the upload and policy workers now report `authentication_failed` or `authentication_required` to
the `MonitoringGate`, which raises one signal per host; the shell stops that host, discards the
credentials, and runs the same join-once path. The spool is kept, so waiting captures upload under
the new device. `device_revoked` still stops the agent for good, so a withdrawal is never undone.
The indicator stays up throughout; neither transparency guarantee changes (`design.md` §4.5).
**Acceptance** With the agent running, restart the Render service: the machine reappears on the
review page by itself within a few minutes and the waiting captures drain.

## 6. Deliberately not in V1

Chunked resumable upload. Supervisor-to-device scoping. React SPA. Perceptual-hash deduplication.
Bandwidth limiting and metered-connection deferral. ZIP export. Flagging and notes. Legal hold.
Subject access export. MSI installer. Docker Compose. Multi-tenancy. Agent self-update. Timelapse.
At-rest encryption of image files and hash-chained audit entries — both still recorded as known
gaps, and neither is a reason to run this on an untrusted network.

## 7. Progress

| Step | Status | Verified |
|---|---|---|
| V01 | ☑ | 817f86a. Device token auth and role gates; suite green. |
| V02 | ☑ | 817f86a. Cross-device write refused with `cross_device_write` and audited. |
| V03 | ☑ | bc4e22d. Admin screens for org, policy, device, audit; routes resolve. |
| V04 | ☑ | 41d258d, 01524d6, 313a606. Blob store, capture models, append-only access log. |
| V05 | ☑ | 6fb565d. Consent keyed on the disclosure digest, not the policy version. |
| V06 | ☑ | 3bb4661, 331e969. Enrol and policy endpoints, ETag revalidation. |
| V07 | ☑ | 30db3bf plus the upload endpoint and blob-rename retry. 687 tests, ruff and mypy clean. Driven over real HTTP on 2026-10-09: enrol, 451 before consent, policy 200 then 304, consent, two-display upload, retry convergence, suppressed capture, digest mismatch 409 — all as specified. |
| V08 | ☑ | 719 tests, ruff and mypy clean. Driven over real HTTP: 451 before consent, two frames leaving exactly one row and one file holding the newer bytes, 409 on a bad digest, 400 on a full-size frame, 405 on POST, and no capture history or `last_capture_at` touched. Revocation removed the frame and recorded it. |
| V09 | ☑ | Three commits: activity intervals, heartbeat, fake-agent harness. 823 tests, ruff and mypy clean. **Milestone A acceptance met** — `tests/test_milestone_a.py` drives enrol, policy, consent, a two-display upload, a live frame, a working day of intervals and a heartbeat through the real endpoints, and the uploaded screenshots are in the database and on disk under the right device. Intervals and heartbeat were also driven over real HTTP against a running server. |
| V10 | ☑ | Schema published and committed, 7 named operations, C# client generated by NSwag 14.7.1 at build time. 853 server tests, 33 client tests, ruff and mypy clean, `dotnet format` clean. `Oversee.Api` builds from the real contract with TreatWarningsAsErrors in force. Drift check proved by changing a serializer and watching it name the field that moved. |
| V11 | ☑ | Two commits. Headless pipeline, then BitBlt plus per-monitor DPI awareness and the source selector. 80 client tests pass with no desktop session; build, `dotnet format` and TreatWarningsAsErrors clean. Verified against this machine's real 1920x1080 screen: DPI awareness applied, not blank, opaque, 229 KB WebP at q70, 53,240 distinct colours, uniform bands at the top edge and bottom 5% so not vertically flipped. WGC deferred to V16b by decision on 2026-10-09. |
| V12 | ☑ | Observation types, the interval state machine, and the three Win32 observers. 121 client tests pass headless; build, `dotnet format` and TreatWarningsAsErrors clean. **Acceptance met** — a scripted hour sampled every ten seconds produces intervals that sum to exactly one hour with no gap and no overlap, and 20 minutes of coding, 10 idle, 15 browsing, 15 locked land where they belong. Real observers verified on this machine: session Active, idle grew 1125ms across an 1100ms wait, foreground resolved to a process name with its extension, and the builder produced one contiguous interval matching the elapsed time. Locked and Disconnected paths are not verified — that needs a locked session or a remote disconnect. |
| V13 | ☑ | SQLite spool plus image files, quota with recorded drops, sweeper. 163 client tests pass; build, `dotnet format` and TreatWarningsAsErrors clean. **Acceptance met** — 40 unsent captures and their images are readable from a store opened while the first was never disposed, so everything is durably committed when `Add` returns; `journal_mode=wal` and `synchronous=FULL` asserted actually in force. ~~**Finding:** the server has no way to learn a drop happened.~~ Closed in V14: the heartbeat reports the window and the server records a `CaptureGap`. |
| V14 | ☑ | Two of four commits so far. (1) Token refresh endpoint with rotation and reuse detection, which V14's agent-side work had nothing to call. 883 server tests, 164 client tests, ruff, mypy and `dotnet format` clean. Driven over real HTTP: five rotations, the new token working, an unknown credential refused without revoking anything, reuse returning `refresh_reused` and revoking the device, and both the access token and the newest credential dead afterwards. Also fixed a silent build fault in the generated client. (2) Heartbeat carries dropped-capture windows into a `CaptureGap` record, closing the P3 gap V13 flagged: 897 server tests; driven over real HTTP with a replayed drop converging on one record, a backwards window and a zero-count drop refused, and two records plus two audit events confirmed on the database. (3) DPAPI credential store and the single-flight token manager: 189 client tests. DPAPI verified on this machine — 502 bytes of ciphertext, no plaintext on disk, exact round trip, ACL inheritance off with only SYSTEM and Administrators. Single-flight proved by removing the gate and watching the concurrency tests hang, then given a timeout so a regression fails instead. Narrowed the no-decode guard, which had started flagging the credential store's `Load`. (4) Policy client with ETag revalidation, a DPAPI-protected last-known-good cache, and a refusal to run with no approved rules: 215 client tests. Cache verified on this machine — 982 bytes of ciphertext, no disclosure text on disk, exact round trip, ACL locked down, a tampered file refused rather than read as "no cache". Fixed two real bugs the tests caught: record equality comparing blocked lists by reference, and the fingerprint property serialising itself into a stack overflow. |
| V15 | ☑ | First of two commits: the transparency logic in `Oversee.Core` — the capture gate, pause budget with a protected ledger, and the indicator seam. **237 client tests pass**, build, `dotnet format` and TreatWarningsAsErrors clean, verified through CI's exact step order in Release. Smart App Control blocked the Debug test assembly but allows the Release one; it judges each build by hash. Recorded as a V25 code-signing requirement, since it will block an unsigned agent on any workstation that has it on. (2) The words a monitored person reads: the account of what is collected derived from the policy so it cannot drift, and each enrolment refusal mapped to something actionable. 288 client tests. Found and fixed a client/server mismatch — my enrolment-code alphabet wrongly included `L` and my grouping check would have rejected codes typed without dashes; it now mirrors the server's normalisation exactly, with the alphabet pinned by a test. (3) The WPF shell: tray icon, non-dismissable disclosure, pause dialog, what-is-monitored, enrolment. 272 of 288 tests pass; the 16 failures are all Smart App Control blocking the regenerated `Oversee.Api.dll`, no logic failures. Ran the agent and looked at it. ~~**Finding: the tray icon lands in the Windows 11 overflow flyout, so `IsVisible` reports true while the person cannot see it.**~~ Closed in V16: the agent writes `IsPromoted` under the notification-area settings key on every startup, re-asserting it because Windows offers no way to detect a person moving the icon back. Fixed two bugs found by running it: `InvariantGlobalization` crashed WPF at startup, and the disclosure fact list was clipped rather than wrapped. |
| V16 | ☑ | First of three commits: the HTTP layer behind the stubs — `OverseeServer` wrapping the generated client with token attachment, a single 401 retry, and ETag revalidation by hand; `Refusals` mapping every server code to what the agent should do; `BackoffPolicy` with full jitter. 319 client tests pass, `dotnet format` clean. (2) The six workers plus the service registration: capture to the spool, drain oldest-first with backoff, heartbeat and intervals, live frames dropped rather than queued. 354 client tests pass. Found three real bugs by running it: a dependency cycle between `TokenManager` and `OverseeServer` that crashed the host on startup via stack overflow, and two worker loops with no per-iteration guard so one transient failure would stop the agent. (3) The shell wired to the real host, the indicator promoted onto the taskbar, and a PowerShell harness driving the whole product end to end (removed in C1, which replaced it with two management commands). **Milestone B acceptance met** — a real agent enrolled against a real server on loopback, the notice was accepted through the window, and a 131 KB 1920x1080 WebP of this screen with `Notepad.exe` in the foreground is in the database under the right device, alongside a live frame. 384 client tests, 897 server tests, ruff, mypy and `dotnet format` clean. Everything above the HTTP layer passed throughout; the end-to-end run found six faults no unit test could have: the display scale factor was never sent and the server refused 0; optional fields were written as `null` where the schema says absent; the published contract offered both multipart and form-urlencoded and the generator picked the encoding that cannot carry a file, so the image went out as the text of a .NET object; `sha256` was published non-nullable so the client refused to send a suppressed capture at all; captures carried the Windows timezone name rather than the IANA one, which the server rejected with a 400 while heartbeats kept working; and an unreadable foreground was recorded as `blocklist`, telling a reviewer a privacy rule applied when the agent was simply blind. Also fixed a build that reported success while compiling a client generated from an older schema, and found that Smart App Control blocks the generator's net10.0 build while allowing its net9.0 one. |
| V16a | ✗ | Dropped on 2026-10-10. SQLite stays; see §2.4. |
| V16b | ✗ | Dropped on 2026-10-10. BitBlt is verified and sufficient; Windows.Graphics.Capture is an optimisation nobody is waiting for. |
| C1 | ☑ | Two commits. (1) CI workflows deleted, PostgreSQL step dropped, server address moved into `oversee.config.json` beside the executable so the setup window asks only for the enrolment code; an agent enrolled against a different server refuses to run rather than re-pointing itself. 391 client tests, 897 server tests, and the acceptance harness passed with the address configured rather than typed. (2) `scripts/` deleted — 900 lines of PowerShell replaced by `issue_code` and `watch_captures`. The harness had found six real bugs, but all six were in the bytes on the wire and `WireFormatTests` now pins them in 70ms; the rest of it was UI automation whose only job was to avoid typing a code, and which could not run unattended anyway because it needs an unlocked desktop. Both commands run for real, not just under test. |
| C2 | ☑ | One long-lived device token instead of an access-and-refresh pair. Server: the JWT, the refresh endpoint, rotation, reuse detection and SimpleJWT are gone; `DeviceCredential` keeps a digest, an issue time and a revocation, and authentication checks it on every request. Client: `TokenManager` went from a single-flight refresh gate to reading one value, and `TokenRefreshClient`, `ITokenRefresher` and the 401-retry path were deleted. Revocation now takes effect on the device's next request rather than within the access token's lifetime, which the old scheme could not offer at any price; what is given up is detecting a copied token, recorded in `2.4` and in `apps/devices/auth.py`. 862 server tests (from 897), 365 client tests (from 391), ruff, mypy and `dotnet format` clean. |
| C3 | ☑ | Made the suites fast rather than small, after measuring. Server 50s → 20s by running 862 tests across eight workers; client 48s → 25s by giving the spool a durability setting so the tests that are not about surviving lost power stop paying for an fsync on every commit — 400 of the client suite's 480 processor-seconds were those. Only 12 tests deleted, all of them live-frame model tests that `test_live_frame.py` already covers through the real endpoint. The planned third was not cut: reading the suite before deleting it showed the cases are load-bearing, and the measurement showed test count was not the cost. 850 server tests, 365 client tests, all green. |
| C4 | ☑ | Deleted the generated API client and what surrounded it: the `Oversee.Api` project, the pinned NSwag generator and its three build-time fallbacks, `drf-spectacular`, the committed schema, the served schema and docs routes, the authentication extension, seven schema-only response serializers, and 36 contract tests. The agent's four JSON calls are now about 190 lines in `AgentApi.cs` and one `JsonAsync` helper; the three that carry an image or a conditional header were always hand-written because the generator could not express them, and those failures were three of the six faults the first end-to-end run found. Also removed four policy settings the agent was required to parse and never read (`keyframe_interval_seconds`, `phash_dedup_distance`, `max_upload_kbps`, `defer_on_metered`), the unused auditor role, and the empty `web/` and `docs/` directories. 809 server tests, 352 client tests, ruff, mypy and `dotnet format` clean. |
| F1 | ☑ | 8096579. The review pages: `apps/review` with a device list, one device's day, and the image itself, behind Django's own login — a route and a decorator, not a sign-in system. 825 server tests, ruff, mypy and format clean. **Verified against a real agent**, not only by the tests: a workstation enrolled, consented, uploaded, and the served page returned a 1920x1080 WebP of that screen with two rows in the access log naming the supervisor and telling the thumbnail apart from the full view. Two faults found by running it, both in my own check script rather than the code: `-match` against an array never sets ``, and the access-log field is `accessed_at` — the second made the log look empty when it was not, which is exactly the wrong thing to be casual about. |
| F1a | ☑ | fe6250b. Shared enrolment key stored as a digest, `manage.py setup`, a silent first run, and the two charts. 784 server tests, 336 client tests, ruff, mypy and `dotnet format` clean. **Driven end to end on a fresh database:** `manage.py setup` printed the key, it went into `oversee.config.json`, and the agent enrolled itself, fetched its policy, recorded consent and began heartbeating with nothing typed at it. The run found one real bug no unit test could: the agent still sent `enrollment_code` while the server had been changed to read `enrollment_key`, and the wire test asserted the client's own spelling so it passed — a 400 on the first real enrolment. C4 removed the generated client and the published schema, so nothing checks these names automatically any more; the name is now spelled out in `WireFormatTests` with a note saying why. The first run happened on a locked desktop, which proved the suppression path by accident: `GetForegroundWindow` returned 0, the agent refused to photograph the lock screen, and the page showed two amber "No picture — windows secure desktop" cards rather than a gap. Rerun once the desktop was unlocked, the same device page then showed two 1920x1080 WebP screenshots of this screen (65 KB each, 45,112 distinct colours, so a real desktop and not a blank frame), thumbnails at 320x180, both charts filled — four moments in the hour bar, `Code.exe` and `explorer.exe` in the application bars — and the summary line counting the suppressed moments alongside the pictures. Two access-log rows named `sam (admin)`, the thumbnail and the full view, and the source address. One fault again in my own check rather than the code: I queried `viewed_by`, which is called `actor`, and grepped the output, so the exception vanished and the log looked empty when it had two rows — the same mistake as F1 and the one worth being least casual about. |
| F2 | ◐ | The live wall: one tile per machine, refreshed every fifteen seconds by about twenty lines of vanilla JavaScript and no library. 801 server tests, ruff and mypy clean. A stale frame is refused by the image route as well as left off the page, so a reviewer cannot reach a frozen screen with nothing around it to say so. Watching is logged by the minute per watcher rather than by the frame — the amendment in F2 above says why, and what is and is not given up. The URL ordering was a real bug the tests caught: `live` was being swallowed by the day route, which matches any string on purpose so a mistyped date shows today, and so it quietly rendered the day page instead of the frame. **Driven end to end:** a real agent's 960x540 preview of this screen appeared on the wall, four fetches inside a minute wrote exactly one `live` access-log row, and when the agent was killed the route started answering 404 and the tile replaced the picture with "Not reporting. The last preview arrived 1 minute ago." |
| F3 | ◐ | Categories and rules an administrator edits, the timeline strip, and a daily summary that accounts for every second. 818 server tests, ruff, mypy and format clean. `Category` and `CategoryRule` live in `apps/activity` because they are meaningless apart from the intervals they classify, and strictly downstream of them: changing a rule re-describes a day and never rewrites it, which has its own test. Rows are kept in four kinds — category, uncategorised, unattended, no data — and the arithmetic that they sum to the elapsed window is asserted directly rather than believed (FR-T1). The strip spans the whole clock face while the rows count only the hours that have happened, so today's hour marks stay true and the rest of the day reads as not yet rather than as missing. The per-application list from F1a is gone: two answers to one question, and this one can name its reasons. Found by the tests: the F1a chart helpers had been placing intervals at nine in the morning *today*, which is in the future when the suite runs at two, so the new clamp correctly ignored them — those tests now use a day that is over. Not yet driven end to end; the owner is testing this one by hand. |
| F4 | ☐ | Retention and a setup guide. |
| F5 | ☐ | Classification results stored on the server. Spec amended 2026-10-17 (§2.9, `spec.md` §5.10); not built. |
| F6 | ◐ | Agent rejoins by itself when a running agent's token is rejected. Built; not yet driven against a restarted Render server. |
| A2 | ◐ | The owner's four rules, 2026-10-11: capture never skips and the interval is back to 60s; offline spooling restated as a rule; the machine name made write-once with the tray menu removed; and the six categories installed. §2.8 records each, including the one that cannot be met in full — a user-session process cannot photograph the Windows lock screen, so "do not skip" is honoured as recording every interval rather than producing a picture of every interval. The review dashboard is untouched, as asked. |
| A1 | ◐ | Agent reduced to one window, at the owner's instruction over four rounds on 2026-10-11. All test code and caches removed (§2.5); pause removed end to end (§2.5); the enrolment key removed so an agent needs only an address (§2.6); the monitoring notice, the consent gate on both halves, and the "what is monitored" screen removed, so the agent captures the moment it starts (§2.7). What is left of the agent's interface is the tray icon, one menu item reading "Register username…", and the window it opens — offered once at first run, dismissible, and reachable afterwards through `/api/v1/agent/identity`. Client builds with 0 warnings and `dotnet format` clean; server ruff, mypy, `manage.py check` and the migration check all clean, with five migrations (`org.0005_drop_pause`, `org.0006_open_enrolment`, `devices.0006_drop_pause`, `devices.0007_registered_username`, `devices.0008_active_on_arrival`). Constitution P4 struck, P7 rewritten, P1 narrowed — all three logged, and the P1 row is the one entry without the legal review the constitution requires for a P1 change. **Not yet run:** the owner is testing by hand, so the window, the tray and capture-without-consent are verified by the compiler and the type checker, not by watching them. |
