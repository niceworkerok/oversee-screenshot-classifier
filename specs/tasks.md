# Oversee — Implementation Tasks

| | |
|---|---|
| **Document** | `specs/tasks.md` (WHO does WHAT, in what order) |
| **Status** | Draft v0.1 |
| **Date** | 2026-10-07 |
| **Derived from** | [`spec.md`](./spec.md) · [`design.md`](./design.md) |

---

## How to read this

- **ID** — stable task identifier. Referenced from commits (`T-214: assemble chunks`) and PRs.
- **Implements** — the [`spec.md`](./spec.md) requirement IDs this task satisfies. A task with no
  requirement ID is infrastructure; a requirement with no task is a planning bug — see the
  [traceability matrix](#traceability-matrix).
- **Dep** — task IDs that must land first.
- **Size** — S ≈ ≤ ½ day, M ≈ 1–2 days, L ≈ 3–5 days, for one engineer.
- **Done when** — the observable condition. "Code written" is never a completion criterion;
  every P0 task ends in a passing automated test or a scripted demo step.

Work the milestones in order. Within a milestone, tasks with no `Dep` relationship can run in
parallel — see the [parallelization notes](#parallelization-notes).

**Definition of Done (all tasks):** code + tests merged to `main`; `ruff`/`mypy`/`dotnet format`
clean; new endpoints present in the OpenAPI schema; new config documented in `.env.example`;
anything a supervisor or monitored user can see has a line in the runbook.

---

## M0 — Foundations

*Goal: both codebases build, test, and deploy with nothing in them.*

| ID | Task | Implements | Dep | Size | Done when |
|---|---|---|---|---|---|
| T-010 | Repo skeleton + `specs/` as the source of truth; `CONTRIBUTING.md` stating spec-first workflow | — | — | S | `server/`, `web/`, `client/`, `specs/`, `docs/` exist; README explains the SDD loop |
| T-011 | Python toolchain: `uv`, Django 5.1, DRF, `drf-spectacular`, `pytest-django`, `ruff`, `mypy`, `structlog` | — | T-010 | S | `uv sync && pytest` green on an empty suite |
| T-012 | Django project with split settings (`base/dev/prod`), `django-environ`, `.env.example` | NFR-8 | T-011 | S | `manage.py check --deploy` passes in prod settings with no secrets in the repo |
| T-013 | Structured logging + `X-Request-Id` middleware and log processor | NFR-9 | T-012 | S | A request emits one JSON line carrying `request_id`, `route`, `latency_ms` |
| T-014 | `/healthz` and `/readyz` (DB writable, media writable, disk below threshold) | NFR-9 | T-012 | S | `/readyz` returns 503 when `MEDIA_ROOT` is read-only — proven by test |
| T-020 | `.NET 8` solution: `Oversee.Agent`, `Oversee.Core`, `Oversee.Api`, `Oversee.Agent.Tests`, `Oversee.Setup` | NFR-10 | T-010 | S | `dotnet build && dotnet test` green; `Oversee.Core` has no WPF reference (enforced by test) |
| T-021 | `Oversee.Core` host scaffold with the five `IHostedService` workers as no-ops + `FakeClock` | — | T-020 | S | Host starts and stops cleanly in a unit test |
| T-030 | Docker Compose: `app`, `proxy` (nginx + TLS), `scheduler`; named volumes for DB and media | — | T-012 | M | `docker compose up` serves `/healthz` over HTTPS on a clean machine |
| T-040 | CI: server lint/type/test job, client build/test job, schema-artifact job | — | T-011, T-020 | M | PRs blocked on red; coverage reported |
| T-050 | `problem+json` exception handler with the [§4.5 code table](./design.md#45-error-contract) | — | T-012 | S | A validation failure returns `application/problem+json` with a stable `code` |

---

## M1 — Server domain model and Admin

*Goal: an administrator can configure everything and enroll a device, with no ingest yet.*

| ID | Task | Implements | Dep | Size | Done when |
|---|---|---|---|---|---|
| T-100 | `org` app: `Organization`, `CapturePolicy` with all [§3.1 fields](./design.md#31-table-detail) and per-org version numbering | FR-L1 | T-012 | M | Editing a referenced policy creates a new version; the old version stays immutable (test) |
| T-101 | `accounts` app: `UserProfile`, three roles, `SupervisorScope`, `resolve_scope(user) -> device_ids` | FR-D2, FR-R7 | T-100 | M | A supervisor with no scope rows resolves to an empty set; test asserts deny-by-default |
| T-102 | `audit` app: `AuditEvent`, `AccessLog`, `AuditEvent.objects.record()`, audit middleware (actor + IP + request id) | FR-D3 | T-013, T-101 | M | Model signals on policy/device/role changes produce audit rows; rows are undeletable via Admin (test) |
| T-110 | `devices` app: `Device`, `EnrollmentToken` (hash-at-rest, single-use, 48h), `DeviceCredential` | FR-A1 | T-100 | M | Token hashing round-trips; a consumed token is rejected; plaintext is never stored (test) |
| T-111 | Device JWT issuance + `IsEnrolledDevice` permission binding `request.device` | FR-A1, FR-S2 | T-110 | M | A token for device A cannot write device B's data → 403 + audited security event (test) |
| T-112 | Rotating refresh tokens with reuse detection ⇒ device revoked + admin alert | FR-A2 | T-111 | M | Replaying a rotated refresh token returns 401 `refresh_reused` and sets `status='revoked'` (test) |
| T-113 | `POST /agent/enroll` — the full happy path and all four failure modes | FR-A1 | T-111 | M | Expired / consumed / unknown token and duplicate fingerprint each return distinct codes and are audited |
| T-114 | Device revoke + decommission actions; heartbeat response carries `commands` | FR-A3 | T-113 | S | After revoke, the next heartbeat returns `device_revoked` (test) |
| T-120 | `ConsentRecord` + `POST /agent/consent`; ingest gate rejecting captures without consent for the current policy version | FR-C1 | T-113 | M | A capture declared by a `pending_consent` device returns 451 `consent_required` (test) |
| T-121 | `GET /agent/policy` with `ETag`/`304` and a `policy_version` + `disclosure_sha256` in the payload | FR-L1, FR-C1 | T-100, T-111 | M | Unchanged policy returns 304; a disclosure edit changes the hash and the version |
| T-130 | Django Admin: policy clone-to-new-version, token create showing plaintext once, device revoke/decommission with confirmation | FR-D1 | T-110, T-100 | M | An admin completes journey [J1](./spec.md#8-primary-user-journeys) steps 1 through "token issued" with no shell access |
| T-131 | Admin hardening: `AuditEventAdmin`/`AccessLogAdmin` read-only; `Screenshot` deliberately unregistered; `django-axes` lockout | FR-D3, FR-D2 | T-102, T-130 | S | Admin exposes no path to view a screenshot image; failed logins are audited (test) |
| T-140 | Model + factory test suite and seed command (`oversee_seed_demo`) | — | T-120 | S | `oversee_seed_demo` creates an org, policy, 2 supervisors with disjoint scopes, 3 devices |

---

## M2 — Ingest API and client contract

*Goal: a fake agent can push captures and events end to end, durably and idempotently.*

| ID | Task | Implements | Dep | Size | Done when |
|---|---|---|---|---|---|
| T-200 | `captures` app models: `CaptureGroup`, `Screenshot`, `ImageAsset`, `ActivityEvent`, `Heartbeat` + [§3.2 indexes](./design.md#32-indexes) | — | T-110 | M | Migrations apply on SQLite; index presence asserted by test |
| T-201 | `BlobStore` interface + `LocalFsBlobStore` with [§3.3 content-addressed layout](./design.md#33-blob-layout) and atomic promotion | NFR-6 | T-012 | M | Promotion is a single `os.replace`; traversal attempt with a non-hex digest raises (test) |
| T-202 | `TaskRunner` seam + `InlineTaskRunner` | — | T-012 | S | Thumbnailing is invoked through the seam, not called directly |
| T-210 | `POST /agent/capture-groups` — declare group + screenshots, create `UploadSession` rows, handle suppressed placeholders | FR-U2, FR-C6, FR-P4 | T-200, T-111 | M | A group with 2 displays returns 2 upload sessions; a `suppressed_blocklist` group returns none |
| T-211 | Group-UUID idempotency: redeclaring a complete group returns `already_complete` | FR-U6 | T-210 | S | Replaying the same group UUID 10× creates exactly one row (test) |
| T-212 | `PUT /agent/uploads/{id}/chunks/{index}` with `Content-Digest`, `received_mask` bookkeeping | FR-U2 | T-210 | M | Out-of-order and duplicate chunks both handled; a chunk for a closed session returns 409 |
| T-213 | `GET /agent/uploads/{id}` resume state | FR-U2 | T-212 | S | Returns exactly the missing chunk indexes |
| T-214 | `POST /agent/uploads/{id}/complete` — stream-assemble, SHA-256 verify, Pillow validate, phash, derive thumb + preview, single-transaction commit | FR-U2, FR-S3, FR-S4 | T-212, T-201, T-202 | L | [§5.2 steps 1–8](./design.md#52-ingest-service) covered by tests incl. digest mismatch reopening the session |
| T-215 | `ImageAsset` dedup + refcount on upsert | FR-P6 | T-214 | M | Two screenshots with identical bytes share one asset with `refcount=2` (test) |
| T-216 | `POST /agent/events` batch ingest, idempotent on `client_event_id` | FR-U7 | T-200 | M | Replaying a 500-event batch adds no duplicates (test) |
| T-217 | `POST /agent/heartbeat` + `oversee_mark_offline` command | FR-U8 | T-200 | S | A device silent for 3 intervals reads as offline |
| T-218 | `POST /agent/pause` with per-day budget accounting and `pause_denied` events | FR-C5 | T-216 | M | Budget exhaustion returns remaining minutes and logs the refusal (test) |
| T-219 | Ingest guards: per-device throttles (429 + `Retry-After`), `max_image_bytes` (413), future-timestamp rejection, disk-full 507 | FR-S5, FR-S3 | T-214 | M | Each guard has a test; a breach raises an admin alert rather than silently dropping |
| **T-220** | **Contract pipeline**: publish OpenAPI 3.1, commit `openapi/schema.json`, generate the C# client with NSwag, CI job that fails on drift | FR-S1 | T-210, T-020 | M | Changing a serializer without regenerating the client turns CI red (R6) |
| T-221 | Python fake-agent harness (`tests/integration/fake_agent.py`) — captures, chunks, resumes, events, heartbeats | NFR-10 | T-220 | M | Harness drives the full M2 surface and is reused by T-550 |
| T-222 | Ingest integration suite: kill mid-upload, resume, digest mismatch, 10 concurrent fake devices | FR-U1, FR-U2, NFR-6 | T-221 | M | No `database is locked` errors; zero lost or duplicated captures |
| T-223 | `oversee_reap_uploads` and `oversee_reconcile_blobs` | NFR-6 | T-214 | S | An orphaned blob is reported and removed; a row with a missing file is reported, never silently deleted |

---

## M3 — Windows agent

*Goal: a real workstation captures, spools, and uploads — transparently.*

| ID | Task | Implements | Dep | Size | Done when |
|---|---|---|---|---|---|
| T-300 | `IScreenSource` + `WgcScreenSource` (Windows.Graphics.Capture), per-monitor-v2 DPI awareness, display enumeration | FR-P4 | T-021 | L | Two displays at mixed DPI produce correctly sized frames with accurate bounds |
| T-301 | `BitBltScreenSource` fallback + source selection with capability probe | FR-P4 | T-300 | M | WGC-unavailable path produces equivalent frames; selection is logged once at startup |
| T-302 | `FakeScreenSource` (synthetic frames, scriptable scenes) | NFR-10 | T-021 | S | The whole pipeline runs headless in CI |
| T-303 | `WebPEncoder` (downscale to long edge, quality) + `PerceptualHash` (64-bit DCT) | FR-P7, FR-P6 | T-302 | M | A 1920×1080 frame encodes ≤ 250 KB; near-identical frames hash within distance 3 (test) |
| T-310 | `IdleDetector` (`GetLastInputInfo`) with idle start/end events | FR-P3 | T-021 | M | Simulated 6-min idle under `FakeClock` emits `IdleStarted` then `IdleEnded(duration)` |
| T-311 | `ForegroundWatcher` (`WinEventHook`) with process name/path/title and the 40% title-distance rule | FR-P2 | T-021 | M | App switch triggers a capture; same-app title churn below threshold does not |
| T-312 | `SessionWatcher` (lock/unlock/disconnect, secure desktop) suppressing capture | FR-P5 | T-021 | M | Locked session emits `SessionStateChanged` and captures nothing — no black frames |
| T-313 | `DisplayTopologyWatcher` (`WM_DISPLAYCHANGE`) | FR-P2 | T-300 | S | Attaching a monitor triggers a `topology_changed` capture |
| T-320 | `SpoolStore` on SQLite with the [§7.4 schema](./design.md#74-spool-schema-client-sqlite); write-file-then-row-then-fsync | FR-U1 | T-021 | L | 40 unsent captures survive `TerminateProcess` + restart (test) |
| T-321 | `SpoolQuotaManager` ring buffer with coalesced `spool_overflow` events | FR-U4 | T-320 | M | At quota the oldest pending entries drop and one event per minute records the range |
| T-322 | `CaptureWorker`: the 9-step [§7.3 pipeline](./design.md#73-capture-pipeline) with gating and `min_capture_gap` | FR-P1, FR-P2, FR-P3, FR-P6 | T-303, T-310, T-320 | L | Interval + activity + dedup + jitter all verified against `FakeClock`/`FakeScreenSource` |
| T-323 | Blocklist evaluation (process + title regex, match timeout fails closed) producing placeholder groups | FR-C6 | T-322 | M | A blocklisted foreground window uploads metadata only; a catastrophic regex times out and suppresses |
| T-330 | `DpapiCredentialStore` (`LocalMachine` + ACL) and `TokenManager` with refresh-on-401 | FR-A1, FR-A2, NFR-8 | T-021 | M | Credentials round-trip; a token-shaped string never appears in logs (test) |
| T-331 | `PolicyWorker`: poll with `ETag`, cache last-known-good, never widen beyond the last served policy, react to revocation | FR-L1, FR-A3 | T-330, T-121 | M | Offline start uses cached policy; `device_revoked` stops capture and purges the spool within one interval |
| T-332 | `ChunkedUploader` with per-chunk persisted acknowledgement and resume | FR-U2 | T-320, T-220 | L | Socket drop mid-upload resumes with only missing chunks after a process restart (test) |
| T-333 | `BackoffPolicy` (exp + full jitter, persisted `next_attempt_at`) and 10-failure quarantine | FR-U3 | T-332 | M | Restart does not reset backoff; one poison item never blocks the queue head (test) |
| T-334 | `BandwidthLimiter` token bucket + metered-connection deferral | FR-U5 | T-332 | M | Measured throughput stays within 10% of `max_upload_kbps` |
| T-335 | `TelemetryWorker`: heartbeats, batched event flush, clock-offset measurement | FR-U7, FR-U8 | T-216, T-217 | M | Heartbeat reports true spool depth; offset is computed from server `Date` |
| T-340 | Tray shell: states and tooltips per [§7.7](./design.md#77-tray-ux); **fatal exit if the icon cannot be created** | FR-C2 | T-020 | M | Icon reflects every state; a forced icon-creation failure terminates the agent before any capture (test) |
| T-341 | `DisclosureGate`: first-run disclosure window, acknowledgement, `POST /agent/consent`, capture blocked until accepted | FR-C1 | T-340, T-120 | M | No spool entry can exist before a consent record — asserted by test, not by inspection |
| T-342 | Capture flash indicator | FR-C3 | T-340 | S | Each capture produces a 2s visible change |
| T-343 | "What is being monitored" window (disclosure + effective policy) | FR-C1, FR-C4 | T-341 | S | Renders the current `disclosure_text` and the live policy values |
| T-344 | "My recent captures" window (own thumbnails, last 24h, from the local spool) | FR-C4 | T-320 | M | Lists captures with timestamps, including ones already uploaded and still on disk |
| T-345 | Pause UI: duration picker, reason, countdown, budget-exhausted message | FR-C5 | T-218, T-340 | M | Pause stops capture within 1s and the reason reaches the server |
| T-346 | Enrollment UI: token entry, error states mapped to the §4.5 codes | FR-A1 | T-330, T-113 | M | Each enrollment failure mode shows a distinct, actionable message |
| T-350 | Single-instance mutex, logon autostart, restart-with-backoff | FR-L2 | T-021 | M | Two instances cannot run in one session; killed agent restarts |
| T-351 | Agent rolling JSON logs with the server's field names and the sent `X-Request-Id` | NFR-9 | T-013, T-021 | S | One capture is traceable across agent and server logs by request id |
| T-352 | Agent resilience suite: kill `-9` mid-upload, 72h accelerated-clock offline run, disk-full spool | FR-U1, FR-U3, FR-U4 | T-333 | M | Zero loss in all three scenarios |

---

## M4 — Review surface

*Goal: a supervisor can actually do journey [J2](./spec.md#8-primary-user-journeys).*

| ID | Task | Implements | Dep | Size | Done when |
|---|---|---|---|---|---|
| T-400 | `HasDeviceScope` permission + scoped queryset helpers used by list *and* detail | FR-R7 | T-101, T-200 | M | Out-of-scope detail fetch returns 404, not 403 (test) |
| T-401 | `GET /review/me` and `GET /review/devices` roster with online state and counters | FR-R1 | T-400, T-217 | M | Roster matches seeded state; a supervisor sees only scoped devices |
| T-402 | Gap derivation service (attribute every gap to a cause; `unexplained` surfaced distinctly) | FR-R2 | T-216, T-400 | L | Idle / paused / offline / blocked / overflow all attributed correctly in fixture data (test) |
| T-403 | `GET /review/devices/{id}/timeline` with timezone handling | FR-R2, NFR-11 | T-402 | M | A device-day renders in supervisor tz with device local time alongside; DST boundary covered by test |
| T-404 | `GET /review/screenshots` cursor pagination + filters (device, range, process, reason, flagged) | FR-R3, FR-R4 | T-400 | M | Stable pagination under concurrent ingest (test) |
| T-405 | FTS5 window-title search behind a `TitleSearchBackend` adapter | FR-R4 | T-404 | M | Title substring search uses the index; `EXPLAIN` asserts no full scan |
| T-406 | Guarded image view (`thumb`/`preview`/`full`) writing `AccessLog` **before** bytes, `no-store`, optional `X-Accel-Redirect` | FR-R2, FR-D3 | T-400, T-201 | M | A test asserts the access row exists even when the client aborts mid-stream |
| T-407 | `Flag` model + create/resolve endpoints, audited | FR-R5 | T-400, T-102 | M | Flags visible across supervisors; each flag produces an audit row |
| T-408 | `GET /review/events` and `GET /review/audit` (admin/auditor only) | FR-R2, FR-D3 | T-400 | S | A supervisor calling `/review/audit` gets 403 |
| T-409 | `GET /review/stats` + Admin dashboard panel with the [§9 counters](./design.md#9-observability) | NFR-9 | T-401 | M | Panel shows captures/hour, failures by code, disk free, unexplained-gap count |
| T-420 | SPA shell: Vite + TS + Tailwind, session auth, CSRF wiring, `openapi-typescript` client, error boundary | — | T-220, T-401 | M | Unauthenticated load redirects to Django login and returns cleanly |
| T-421 | Roster view with 30s polling | FR-R1 | T-420 | M | Matches J2 step 1 |
| T-422 | Timeline view: virtualized strip, lazy thumbnails, labelled keyboard-focusable gap bands | FR-R2, NFR-4, NFR-12 | T-421, T-403 | L | 500 captures render < 1.5s p95; gap bands announced to screen readers |
| T-423 | Grid / contact-sheet view with infinite scroll | FR-R3 | T-421, T-404 | M | Keyboard navigable; thumbnails only |
| T-424 | Lightbox: preview on open, full resolution behind an explicit action | FR-R3 | T-422 | M | A hover never fetches full resolution; the full view is a separate audited access |
| T-425 | Filter bar with URL-synced state | FR-R4 | T-423, T-405 | M | A copied URL reproduces the exact view |
| T-426 | Flagging UI with optimistic mutation | FR-R5 | T-424, T-407 | M | J2's flag step completes in the UI |
| T-427 | Visible accountability: "your views are logged" footer + per-screenshot view count | R4 | T-406 | S | Both appear for every supervisor |
| T-428 | Accessibility pass: keyboard map, focus order, AA contrast, reduced motion | NFR-12 | T-422, T-423 | M | `axe` clean on roster, timeline, grid, lightbox |

---

## M5 — Retention, security hardening, and scale

*Goal: the things that make it deployable rather than demoable.*

| ID | Task | Implements | Dep | Size | Done when |
|---|---|---|---|---|---|
| T-500 | `oversee_retention`: delete expired groups, decrement refcounts, unlink at zero, `RetentionRun` + audit summary | FR-D4 | T-215, T-102 | L | 0-day retention deletes **rows and files**; a shared asset is not unlinked early (both tested) |
| T-501 | Scheduler container wiring for all [§5.6 commands](./design.md#56-background-work) | — | T-030, T-500 | S | Each command runs on cadence and logs a structured summary |
| T-502 | Subject access export (captures, events, consent, who-viewed) for one monitored user | FR-D5 | T-406, T-500 | M | Archive contents verified against fixtures by test |
| T-510 | Security regression suite as a required CI gate: cross-device write, out-of-scope 404, image-without-`AccessLog`, undeletable audit row, no secrets in logs, decompression bomb, path traversal | FR-S2, FR-R7, FR-D3, FR-S3, NFR-8 | T-406, T-500 | M | All seven pass and the job is non-skippable |
| T-511 | TLS enforcement client-side (no override UI) + optional SPKI pinning | NFR-7 | T-332 | M | A MITM proxy with an untrusted cert is rejected with no user-visible bypass |
| T-512 | `django-axes` lockout tuning + auth event auditing | FR-D3 | T-131 | S | Lockout and audit rows verified by test |
| T-550 | **Scale and concurrency load test**: 20 fake devices × 2 displays × 30s interval for 1h | NFR-4, NFR-5, R1 | T-221, T-422 | M | No `database is locked`; ingest p95 within budget; timeline p95 < 1.5s; results recorded in `docs/load-report.md` |
| T-551 | Agent footprint measurement on a real workstation over 8h | NFR-1, NFR-2 | T-352 | M | CPU ≤ 3% avg, RSS ≤ 150 MB, capture < 500 ms for two 1080p displays; recorded in the same report |
| T-552 | Capacity and disk-pressure behaviour: 85% alert, 507 above 95%, agent backs off and keeps spooling | R2 | T-219, T-333 | M | End-to-end test fills a tmp volume and asserts no data loss |

---

## M6 — Packaging, docs, and acceptance

| ID | Task | Implements | Dep | Size | Done when |
|---|---|---|---|---|---|
| T-600 | WiX v4 MSI: per-machine install, `ENROLL_TOKEN` property, logon task registration | FR-L2 | T-346 | L | `msiexec /qn ENROLL_TOKEN=…` enrolls silently on a clean VM |
| T-601 | Clean uninstall: binaries, spool, credentials removed; `decommission` reported to the server | FR-L3 | T-600, T-114 | M | Post-uninstall the machine holds no Oversee data and the device reads `decommissioned` |
| T-610 | Deployment runbook: bring-up, TLS certs, scheduler, backup + **restore drill**, disk monitoring | — | T-501 | M | A second engineer deploys from the runbook alone, and restores from a backup |
| T-611 | Administrator guide: policy design, blocklist authoring, retention, enrollment, revocation | FR-D1 | T-130 | M | Covers every Admin surface with no reference to the shell |
| T-612 | Supervisor guide, including an explicit statement that supervisor views are audited | FR-R*, R4 | T-426 | S | Reviewed and signed off by whoever owns the deployment policy |
| T-613 | Monitored-user notice template for the deploying organization (disclosure text starting point) | FR-C1 | T-343 | S | Plain-language; names what is captured, interval, retention, and who can view |
| T-620 | Playwright E2E for the SPA half of the acceptance scenario | — | T-426 | M | Steps 7–8 of [§11](./spec.md#11-acceptance--poc-done) automated |
| T-621 | Scripted acceptance run of all ten [§11](./spec.md#11-acceptance--poc-done) steps (fake agent for 1–6, 9–10; real VM checklist for display capture) | §11 | T-620, T-601 | M | One command plus a short manual checklist produces a pass/fail report |
| T-622 | POC sign-off: load report, footprint report, acceptance report, open-issue list, go/no-go on the §12 migration | — | T-621, T-550 | S | Report filed in `docs/`; P2 items triaged into a backlog |

---

## Parallelization notes

Three tracks run concurrently once **M0** lands:

```mermaid
gantt
    dateFormat X
    axisFormat %s
    section Server
    M0 foundations      :m0, 0, 1
    M1 domain + admin   :m1, after m0, 2
    M2 ingest + contract:m2, after m1, 3
    M4 review API       :m4a, after m2, 2
    M5 retention + sec  :m5, after m4a, 2
    section Client
    M0 client scaffold  :c0, after m0, 1
    M3 capture + spool  :c1, after c0, 3
    M3 upload + tray    :c2, after m2, 3
    section Web
    SPA shell           :w0, after m2, 1
    M4 SPA views        :w1, after m4a, 3
    section Close
    M6 packaging        :m6, after m5, 2
```

- **T-220 (contract) is the pivot.** Everything client-side that touches the network waits on it;
  everything before it (capture, encode, spool, tray, activity detection — T-300 through T-323,
  T-340, T-342, T-344) does not. Land T-220 early in M2, not at the end.
- The client capture track (T-300–T-323) needs no server at all — `FakeScreenSource` and the spool
  are self-contained. Start it in parallel with M1.
- The SPA track needs only the OpenAPI schema plus T-401; build roster and timeline against
  seeded data (T-140) before real captures exist.
- **Do not defer T-510 to the end.** Add each security regression test as its matching feature
  lands; a security suite written after the fact tests what was built, not what was required.

## Critical path

`T-010 → T-012 → T-110 → T-111 → T-200 → T-210 → T-212 → T-214 → T-220 → T-332 → T-322 → T-402 → T-422 → T-500 → T-621`

Rough POC estimate: **9–12 engineer-weeks**, or 5–7 calendar weeks with one backend, one
Windows, and one frontend engineer working the three tracks.

## Deferred (P2) — explicitly not in the POC

`FR-A4` tamper reporting · `FR-P8` cursor and region redaction · `FR-L4` agent self-update ·
`FR-R6` ZIP export · `FR-D6` legal hold — plus everything in
[`design.md` §12](./design.md#12-production-migration-path). Each needs a task set written before
it is started; none may be smuggled in as "while we're here" scope.

---

## Traceability matrix

Every P0/P1 requirement maps to at least one task, and every task maps back to a requirement or
is explicitly infrastructure.

| Requirement | Pri | Tasks |
|---|---|---|
| FR-C1 disclosure before capture | P0 | T-120, T-121, T-341, T-343, T-613 |
| FR-C2 persistent indicator | P0 | T-340 |
| FR-C3 capture notification | P1 | T-342 |
| FR-C4 self-service transparency | P1 | T-343, T-344 |
| FR-C5 privacy pause | P1 | T-218, T-345 |
| FR-C6 blocklist | P1 | T-210, T-323 |
| FR-C7 own screen only | P0 | T-300, T-301 |
| FR-A1 token enrollment | P0 | T-110, T-111, T-113, T-330, T-346 |
| FR-A2 credential rotation | P1 | T-112, T-330 |
| FR-A3 remote revocation | P0 | T-114, T-331 |
| FR-A4 tamper reporting | P2 | *deferred* |
| FR-P1 interval capture | P0 | T-322 |
| FR-P2 activity-triggered capture | P0 | T-311, T-313, T-322 |
| FR-P3 idle suppression | P0 | T-310, T-322 |
| FR-P4 multi-monitor | P0 | T-210, T-300, T-301 |
| FR-P5 locked / secure desktop | P1 | T-312 |
| FR-P6 near-duplicate suppression | P1 | T-215, T-303, T-322 |
| FR-P7 encoding | P0 | T-303 |
| FR-P8 cursor + redaction | P2 | *deferred* |
| FR-U1 durable spool | P0 | T-320, T-222, T-352 |
| FR-U2 chunked resumable upload | P0 | T-210, T-212, T-213, T-214, T-332 |
| FR-U3 offline tolerance + backoff | P0 | T-333, T-352 |
| FR-U4 quota ring buffer | P0 | T-321, T-352 |
| FR-U5 bandwidth ceiling | P1 | T-334 |
| FR-U6 idempotent ingest | P0 | T-211 |
| FR-U7 event batching | P1 | T-216, T-335 |
| FR-U8 heartbeat | P0 | T-217, T-335 |
| FR-L1 server-driven policy | P0 | T-100, T-121, T-331 |
| FR-L2 autostart + resilience | P1 | T-350, T-600 |
| FR-L3 clean uninstall | P1 | T-601 |
| FR-L4 self-update | P2 | *deferred* |
| FR-S1 REST ingest API | P0 | T-220 |
| FR-S2 device-scoped authz | P0 | T-111, T-510 |
| FR-S3 ingest validation | P0 | T-214, T-219, T-510 |
| FR-S4 thumbnailing | P0 | T-214 |
| FR-S5 ingest rate limiting | P1 | T-219 |
| FR-R1 roster | P0 | T-401, T-421 |
| FR-R2 timeline + gap bands | P0 | T-402, T-403, T-406, T-408, T-422 |
| FR-R3 grid + lightbox | P1 | T-404, T-423, T-424 |
| FR-R4 filtering + search | P1 | T-404, T-405, T-425 |
| FR-R5 flagging | P1 | T-407, T-426 |
| FR-R6 export | P2 | *deferred* |
| FR-R7 scoped visibility | P0 | T-101, T-400, T-510 |
| FR-D1 Admin configuration | P0 | T-130, T-611 |
| FR-D2 role model | P0 | T-101, T-131 |
| FR-D3 audit log | P0 | T-102, T-131, T-406, T-408, T-512, T-510 |
| FR-D4 retention + deletion | P0 | T-500 |
| FR-D5 subject access request | P1 | T-502 |
| FR-D6 legal hold | P2 | *deferred* |
| NFR-1/2 agent footprint + latency | — | T-551 |
| NFR-3 freshness | — | T-550 |
| NFR-4 review responsiveness | — | T-422, T-550 |
| NFR-5 POC capacity | — | T-550 |
| NFR-6 durability | — | T-201, T-214, T-222, T-223 |
| NFR-7 transport security | — | T-511 |
| NFR-8 secret handling | — | T-012, T-330, T-510 |
| NFR-9 observability | — | T-013, T-014, T-351, T-409 |
| NFR-10 testability | — | T-020, T-302, T-221 |
| NFR-11 timezone correctness | — | T-403 |
| NFR-12 accessibility | — | T-422, T-428 |
| NFR-13 platforms | — | T-300, T-600 |
