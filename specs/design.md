# Oversee — Technical Design

| | |
|---|---|
| **Document** | `specs/design.md` (HOW) |
| **Status** | Draft v0.1 |
| **Date** | 2026-10-07 |
| **Implements** | [`spec.md`](./spec.md) |
| **Related** | [`tasks.md`](./tasks.md) · [`constitution.md`](./constitution.md) |

---

## 1. Technology decisions

| Layer | Choice | Why |
|---|---|---|
| Backend framework | **Django 5.1**, Python 3.12 | Admin surface comes free (FR-D1), mature ORM/migrations, one deployable for API + admin |
| API layer | **Django REST Framework 3.15** | Chosen stack. Mature serializer/permission/throttle primitives; `drf-spectacular` gives the OpenAPI 3.1 contract |
| API schema | **drf-spectacular** → OpenAPI 3.1 | Single source of truth for the generated C# client (FR-S1) |
| Device auth | **djangorestframework-simplejwt**, rotating refresh | Short-lived device access tokens, revocable, no server session state per device |
| Supervisor auth | Django **session cookie** + CSRF (SPA same-origin) | No token-in-JS exposure; the SPA is served same-origin through the reverse proxy |
| Database | **SQLite 3.40+**, WAL mode | POC scale per [`spec.md` NFR-5](./spec.md#6-non-functional-requirements). Postgres-compatible model layer from day one |
| Image store | **Local filesystem**, content-addressed | No object-store dependency for the POC; the `BlobStore` interface keeps S3/MinIO a drop-in |
| Image processing | **Pillow** (+ `pillow-heif` not needed; WebP is in Pillow) | Thumbnail/preview derivation, format validation |
| Background work | **Management commands** + a `TaskRunner` seam | No broker in the POC; retention and maintenance run from the scheduler. Celery slots in behind the seam later (§12) |
| Review UI | **React 19 + TypeScript + Vite**, TanStack Query, Tailwind | Chosen stack; the thumbnail timeline and lightbox need real client-side state |
| Admin UI | **Django Admin** (lightly customized) | Config, tokens, roles, retention, audit — not the review experience |
| Desktop client | **.NET 8**, WPF tray shell + `Microsoft.Extensions.Hosting` worker | LTS, per-monitor DPI support, single-file publish, first-class Win32 interop |
| Client capture | **Windows.Graphics.Capture** (primary), BitBlt fallback | GPU-path capture, correct on DWM/hardware-accelerated windows; BitBlt for Win10 pre-1903 edge cases |
| Client storage | **SQLite** (`Microsoft.Data.Sqlite`) + files on disk | Durable spool (FR-U1) with no service dependency |
| Client HTTP | `HttpClient` + **Polly** | Retry, circuit breaker, backoff with jitter (FR-U3) |
| Generated client | **NSwag** from the live OpenAPI schema | Keeps the client in lockstep with the API; drift shows up when the client is regenerated (R6) |
| Packaging | **WiX v4** MSI (per-machine), **Docker Compose** for the server | Enterprise-standard install; one-command server bring-up |

### 1.1 Rejected alternatives

- **Celery + Redis for the POC** — one broker to operate for two periodic jobs. Thumbnailing is
  ~40 ms with Pillow and runs inline on upload completion; retention runs nightly from the
  scheduler. The `TaskRunner` seam means adopting Celery later is a config change, not a rewrite.
- **Storing images as DB BLOBs** — would make SQLite the throughput bottleneck and break
  streamed serving. Bytes go to the filesystem; the DB holds metadata only (R1).
- **Direct static serving of `MEDIA_ROOT`** — every image read must pass an authorization check
  and write an `AccessLog` row first (FR-R2, FR-R7). Media is never web-root reachable.
- **Windows Service for the agent** — session 0 isolation makes desktop capture awkward and
  invisible-by-default conflicts with FR-C2. The agent is a per-user logon app with a tray icon.
- **gRPC ingest** — chunked HTTP `PUT` is resumable, proxy-friendly, and trivially debuggable;
  the throughput gain is irrelevant at POC scale.

---

## 2. System architecture

```mermaid
flowchart TB
    subgraph WS["Windows Workstation"]
        direction TB
        TRAY["Tray icon (WPF)<br/>indicator only, no windows"]
        CAP["Capture Engine<br/>WGC / BitBlt · WebP encode · phash"]
        ACT["Activity Monitor<br/>idle · foreground · session · topology"]
        SPOOL[("Spool<br/>SQLite + image files")]
        UP["Uploader<br/>chunked · Polly backoff · bandwidth cap"]
        POL["Policy Client<br/>poll · cache LKG"]
        SEC["Credential Store<br/>DPAPI LocalMachine"]
        ACT --> CAP --> SPOOL --> UP
        TRAY --- CAP
        POL --> CAP
        POL --> ACT
        SEC --- UP
        SEC --- POL
    end

    PROXY["Reverse proxy<br/>TLS 1.2+ · nginx/Caddy"]
    UP -- "HTTPS /api/v1" --> PROXY
    POL -- "HTTPS /api/v1" --> PROXY

    subgraph SRV["Oversee Server (single host)"]
        direction TB
        API["DRF API<br/>ingest · policy · review"]
        ADM["Django Admin<br/>config · roles · audit"]
        ING["Ingest Service<br/>assemble · verify · thumbnail"]
        AUTHZ["Scope & Audit Layer"]
        CMD["Management commands<br/>retention · reconcile · stats"]
        DB[("SQLite WAL<br/>metadata")]
        FS[("MEDIA_ROOT<br/>content-addressed blobs")]
        API --> AUTHZ --> DB
        API --> ING --> DB
        ING --> FS
        ADM --> DB
        CMD --> DB
        CMD --> FS
    end

    PROXY --> API
    PROXY --> ADM
    SPA["Review SPA<br/>React · timeline · grid · flags"]
    PROXY --> SPA
    SPA -- "session cookie + CSRF" --> PROXY
```

### 2.1 Request paths

| Path | Served by | Auth |
|---|---|---|
| `/api/v1/agent/**` | DRF ingest views | Device JWT (`Authorization: Bearer`) |
| `/api/v1/review/**` | DRF review views | Django session + CSRF |
| `/api/v1/review/screenshots/{id}/image` | Guarded `FileResponse` (POC) / `X-Accel-Redirect` (prod) | Session + scope check + mandatory `AccessLog` write |
| `/admin/**` | Django Admin | Session, `admin`/`auditor` role |
| `/` and `/assets/**` | Vite build output, static | Public shell; data requires auth |
| `/healthz`, `/readyz` | Plain Django views | Unauthenticated, no data |

---

## 3. Data model

```mermaid
erDiagram
    Organization ||--o{ CapturePolicy : "owns"
    Organization ||--o{ Device : "owns"
    Organization ||--o{ UserProfile : "has"
    CapturePolicy ||--o{ Device : "applies to"
    CapturePolicy ||--o{ ConsentRecord : "version acked"
    EnrollmentToken ||--o| Device : "consumed by"
    Device ||--o{ DeviceCredential : "rotates"
    Device ||--o{ CaptureGroup : "produces"
    Device ||--o{ ActivityEvent : "emits"
    Device ||--o{ ConsentRecord : "records"
    Device ||--o{ Heartbeat : "reports"
    CaptureGroup ||--o{ Screenshot : "contains"
    ImageAsset ||--o{ Screenshot : "backs"
    Screenshot ||--o{ UploadSession : "received via"
    UploadSession ||--o{ UploadChunk : "assembled from"
    Screenshot ||--o{ Flag : "flagged by"
    Screenshot ||--o{ AccessLog : "viewed in"
    UserProfile ||--o{ SupervisorScope : "scoped by"
    SupervisorScope }o--o{ Device : "grants"
    UserProfile ||--o{ AuditEvent : "actor of"
```

### 3.1 Table detail

**`Organization`** — `id`, `name`, `slug`, `created_at`. One row in the POC; present so
multi-tenancy is a filter addition, not a schema migration.

**`UserProfile`** — one-to-one with `auth.User`. `organization`, `role`
(`admin` | `supervisor` | `auditor`), `display_timezone`, `is_active`. Role is authoritative for
permissions; Django groups mirror it for Admin convenience only.

**`SupervisorScope`** — `supervisor` (FK UserProfile), `device` (FK Device), `granted_by`,
`granted_at`. Unique on (supervisor, device). A supervisor with no rows sees nothing — deny by
default (FR-R7).

**`CapturePolicy`** — versioned and immutable once referenced. `organization`, `version` (int,
auto-increment per org), `is_active`, plus:

| Field | Default | Spec |
|---|---|---|
| `capture_interval_seconds` | 180 | FR-P1 |
| `interval_jitter_pct` | 15 | FR-P1 |
| `min_capture_gap_seconds` | 30 | FR-P2 |
| `idle_threshold_seconds` | 300 | FR-P3 |
| `keyframe_interval_seconds` | 1800 | FR-P6 |
| `phash_dedup_distance` | 3 | FR-P6 |
| `image_long_edge_px` | 1920 | FR-P7 |
| `webp_quality` | 70 | FR-P7 |
| `max_image_bytes` | 1500000 | FR-S3 |
| `max_spool_mb` | 2048 | FR-U4 |
| `max_upload_kbps` | 512 | FR-U5 |
| `defer_on_metered` | true | FR-U5 |
| `heartbeat_interval_seconds` | 60 | FR-U8 |
| `policy_poll_interval_seconds` | 300 | FR-L1 |
| `pause_max_minutes` | 15 | FR-C5 |
| `pause_daily_budget_minutes` | 60 | FR-C5 |
| `blocked_processes` | `[]` (JSON) | FR-C6 |
| `blocked_title_patterns` | `[]` (JSON, RE2-safe) | FR-C6 |
| `retention_days` | 30 | FR-D4 |
| `disclosure_text` | — (Markdown) | FR-C1 |

Editing an active policy creates a new version; `Device.policy_version_applied` tracks what each
agent last fetched, so the roster shows stale agents.

**`EnrollmentToken`** — `token_hash` (SHA-256; the plaintext is shown once at creation and never
stored), `organization`, `policy` (FK), `created_by`, `expires_at` (default +48h), `consumed_at`,
`consumed_by_device`, `note`. Single-use (FR-A1).

**`Device`** — `id` (UUIDv7), `organization`, `policy`, `hostname`, `os_version`,
`machine_fingerprint` (unique per org), `agent_version`, `os_username`, `os_user_sid`,
`display_topology` (JSON), `timezone`, `status` (`pending_consent` | `active` | `revoked` |
`decommissioned`), `enrolled_at`, `revoked_at`, `revoked_by`, `last_heartbeat_at`,
`last_capture_at`, `last_seen_ip`, `spool_depth`, `clock_offset_ms`, `policy_version_applied`.
`last_seen_ip` is set from the connecting address on enrol, heartbeat, and upload, and is how
the supervisor recognises a machine now that the agent asks for no name (FR-A4, FR-R1).

**`DeviceCredential`** — `device`, `refresh_token_hash`, `issued_at`, `expires_at`, `rotated_to`
(self-FK), `used_at`, `revoked`. Reuse of an already-rotated token sets `Device.status='revoked'`
and raises an alert (FR-A2).

**`ConsentRecord`** — `device`, `policy` (FK, the acknowledged version), `os_username`,
`acknowledged_at_utc`, `acknowledged_at_local`, `disclosure_sha256`, `agent_version`,
`source_ip`. Append-only. Ingest rejects captures from a device with no consent record for its
current policy version (FR-C1).

**`CaptureGroup`** — `id` (client UUIDv7, PK — gives idempotency for free, FR-U6), `device`,
`captured_at_utc`, `captured_at_local`, `device_timezone`, `received_at_utc`,
`clock_offset_ms`, `reason` (enum), `foreground_process`, `foreground_exe_path`,
`foreground_title`, `foreground_display_index`, `suppressed` (null | `blocklist` | `locked` |
`secure_desktop`), `display_count`.

**`ImageAsset`** — content-addressed blob. `sha256` (PK), `byte_size`, `width`, `height`,
`format`, `phash` (64-bit int), `rel_path`, `thumb_rel_path`, `preview_rel_path`, `refcount`,
`created_at`. Identical frames across devices or times store once; `refcount` reaching zero in
the retention job is what actually unlinks files (FR-D4). *Added 2026-10-17 (FR-K1):*
`classification_status` (`""` until a result arrives, then `done` or `failed`),
`classification_scores` (JSON, null), `classification_top` (blank), `classification_error`
(blank), `classification_model` (blank), `classified_at` (null). On the image rather than the
screenshot, so identical frames carry one classification. Deleting the image deletes it.

**`Screenshot`** — `id` (UUIDv7), `group` (FK), `device` (denormalized for scope filtering and
index locality), `display_index`, `display_bounds` (JSON), `scale_factor`, `is_foreground`,
`asset` (FK ImageAsset, nullable), `duplicate_of` (self-FK, nullable — FR-P6),
`captured_at_utc` (denormalized for timeline range scans), `upload_state`
(`pending` | `complete` | `failed` | `suppressed`).

**`UploadSession`** — `id` (UUIDv7), `screenshot` (FK), `device`, `declared_bytes`,
`declared_sha256`, `chunk_size`, `chunk_count`, `received_mask` (bytes bitmap),
`state` (`open` | `assembling` | `complete` | `aborted` | `expired`), `created_at`,
`completed_at`, `temp_path`, `error_code`. Sessions open > 24h are reaped by
`oversee_reap_uploads`.

**`UploadChunk`** — `session`, `index`, `byte_size`, `sha256`, `received_at`. Unique on
(session, index); a re-sent chunk with a matching digest is a no-op `200`.

**`ActivityEvent`** — `id`, `device`, `kind` (`idle_started` | `idle_ended` | `session_locked` |
`session_unlocked` | `session_disconnected` | `pause_started` | `pause_ended` |
`pause_denied` | `app_focus_changed` | `spool_overflow` | `topology_changed` |
`agent_started` | `agent_stopped_unexpected` | `clock_skew`), `occurred_at_utc`,
`received_at_utc`, `duration_seconds` (nullable), `reason_text` (nullable), `payload` (JSON),
`client_event_id` (unique per device, for idempotent batch replay).

**`Heartbeat`** — `device`, `received_at`, `agent_version`, `spool_depth`, `spool_bytes`,
`last_capture_at`, `paused_until`, `clock_offset_ms`. Retained 7 days (short TTL — it is
operational telemetry, not evidence).

**`Flag`** — `screenshot`, `created_by`, `created_at`, `reason` (enum + free text), `note`,
`resolved_at`, `resolved_by` (FR-R5).

**`AccessLog`** — `actor` (FK UserProfile), `screenshot`, `variant` (`thumb` | `preview` |
`full`), `accessed_at`, `source_ip`, `user_agent`, `request_id`. Written **before** bytes are
served (FR-R2). Separated from `AuditEvent` because it is high-volume and queried differently.

**`AuditEvent`** — `actor` (nullable for system actions), `action` (dotted string, e.g.
`policy.updated`, `device.revoked`, `retention.purge`, `auth.login_failed`), `target_type`,
`target_id`, `occurred_at`, `source_ip`, `request_id`, `detail` (JSON). Append-only: no Admin
add/change/delete permission, enforced by `ModelAdmin` and an `on_delete`-blocking DB trigger
(FR-D3).

**`RetentionRun`** — `started_at`, `finished_at`, `policy`, `cutoff`, `groups_deleted`,
`screenshots_deleted`, `assets_unlinked`, `bytes_freed`, `errors` (JSON).

### 3.2 Indexes

| Index | Serves |
|---|---|
| `Screenshot(device, captured_at_utc DESC)` | Timeline range scan (NFR-4) |
| `Screenshot(group)` | Group expansion |
| `CaptureGroup(device, captured_at_utc DESC)` | Roster + timeline |
| `CaptureGroup(foreground_process, captured_at_utc)` | Process filter (FR-R4) |
| FTS5 virtual table on `CaptureGroup.foreground_title` | Title substring search without a scan (FR-R4); becomes a Postgres GIN/trigram index in prod |
| `ActivityEvent(device, occurred_at_utc)` | Gap-band rendering (FR-R2) |
| `ActivityEvent(device, client_event_id)` unique | Idempotent event batches |
| `ImageAsset(phash)` | Dedup lookups |
| `AccessLog(screenshot, accessed_at)`, `AccessLog(actor, accessed_at)` | "Who viewed this" (FR-D5) and per-supervisor audit |
| `UploadSession(state, created_at)` | Reaper |

### 3.3 Blob layout

```
MEDIA_ROOT/
  blobs/<sha256[0:2]>/<sha256[2:4]>/<sha256>.webp        # original
  derived/thumb/<sha256[0:2]>/<sha256>.webp              # 320px long edge
  derived/preview/<sha256[0:2]>/<sha256>.webp            # 1280px long edge
  tmp/uploads/<upload_session_id>/<chunk_index>          # pre-assembly, reaped
```

Content addressing makes writes idempotent and retries harmless. Two-level fan-out keeps
directory sizes sane. `MEDIA_ROOT` sits outside any static root and is served only through the
guarded view.

---

## 4. API contract

Base `/api/v1`. `drf-spectacular` publishes the schema at `/api/v1/schema/` and Swagger UI at
`/api/v1/docs/` (admin-only in non-debug). Every request carries `X-Request-Id`; the server
echoes it and logs it (NFR-9).

### 4.1 Agent endpoints (device JWT unless noted)

| Method | Path | Purpose | Spec |
|---|---|---|---|
| `POST` | `/agent/enroll` | Exchange enrollment token for device id + token pair. **Unauthenticated**, throttled 5/min/IP | FR-A1 |
| `POST` | `/agent/token/refresh` | Rotate refresh token; reuse ⇒ 401 + device revoked | FR-A2 |
| `GET` | `/agent/policy` | Current policy document + `ETag`; `304` when unchanged | FR-L1 |
| `POST` | `/agent/consent` | Record disclosure acknowledgement | FR-C1 |
| `POST` | `/agent/capture-groups` | Declare a group + its screenshots; returns an `UploadSession` per non-suppressed screenshot | FR-U2 |
| `GET` | `/agent/uploads/{id}` | Resume state: `received_chunks`, `missing_chunks` | FR-U2 |
| `PUT` | `/agent/uploads/{id}/chunks/{index}` | Upload one chunk (`application/octet-stream`, `Content-Digest` required) | FR-U2 |
| `POST` | `/agent/uploads/{id}/complete` | Assemble, verify digest, derive thumbs, mark complete | FR-U2, FR-S4 |
| `POST` | `/agent/uploads/{id}/abort` | Release a session the client has given up on | — |
| `POST` | `/agent/events` | Batch activity events (≤ 500/request) | FR-U7 |
| `POST` | `/agent/heartbeat` | Liveness + spool depth; response may carry `commands: ["revoked", "policy_changed"]` | FR-U8, FR-A3 |
| `POST` | `/agent/pause` | Request a pause; returns granted window or remaining budget | FR-C5 |

### 4.2 Review endpoints (session + CSRF, scope-filtered)

| Method | Path | Purpose | Spec |
|---|---|---|---|
| `GET` | `/review/me` | Current user, role, timezone, scope summary | — |
| `GET` | `/review/devices` | Roster with online state and counters | FR-R1 |
| `GET` | `/review/devices/{id}/timeline?date=&tz=` | Ordered groups + gap bands for one device-day | FR-R2 |
| `GET` | `/review/screenshots` | Cursor-paginated grid; filters `device`, `from`, `to`, `process`, `title`, `reason`, `flagged` | FR-R3, FR-R4 |
| `GET` | `/review/screenshots/{id}` | Metadata + sibling displays in the group | FR-R3 |
| `GET` | `/review/screenshots/{id}/image?variant=thumb\|preview\|full` | Image bytes; writes `AccessLog` first | FR-R2, FR-D3 |
| `POST` | `/review/screenshots/{id}/flags` | Create a flag | FR-R5 |
| `PATCH` | `/review/flags/{id}` | Resolve / edit note | FR-R5 |
| `GET` | `/review/events?device=&from=&to=` | Raw activity timeline | FR-R2 |
| `GET` | `/review/audit` | Audit log, `admin`/`auditor` only | FR-D3 |

Pagination is **cursor-based** on `(captured_at_utc, id)` — offset pagination degrades badly over
a day of captures and shifts under concurrent ingest.

### 4.3 Upload sequence

```mermaid
sequenceDiagram
    participant A as Agent
    participant S as Server
    participant FS as Blob store

    A->>A: capture → encode → spool (durable before any network I/O)
    A->>S: POST /agent/capture-groups {group uuid, screenshots[], digests}
    alt group uuid already complete
        S-->>A: 200 {already_complete: true}  // FR-U6
    else new
        S-->>A: 201 {uploads: [{id, chunk_size, chunk_count}]}
    end
    loop each chunk, bandwidth-capped
        A->>S: PUT /agent/uploads/{id}/chunks/{n}
        S->>FS: write tmp/uploads/{id}/{n}
        S-->>A: 204
    end
    A->>S: POST /agent/uploads/{id}/complete
    S->>FS: assemble → SHA-256 verify
    alt digest mismatch
        S-->>A: 409 digest_mismatch (chunks discarded, session reopened)
    else ok
        S->>FS: move to blobs/, derive thumb + preview
        S->>S: one transaction: ImageAsset upsert, Screenshot.complete, Device.last_capture_at
        S-->>A: 200 {screenshot_id}
        A->>A: delete spool entry  // only now
    end

    Note over A,S: Connection lost mid-upload
    A->>S: GET /agent/uploads/{id}
    S-->>A: 200 {missing_chunks: [3]}
    A->>S: PUT .../chunks/3 → complete
```

### 4.4 Enrollment sequence

```mermaid
sequenceDiagram
    actor Ad as Administrator
    participant DA as Django Admin
    actor U as Monitored User
    participant A as Agent
    participant S as Server

    Ad->>DA: create EnrollmentToken (policy, expiry, note)
    DA-->>Ad: plaintext token (shown once)
    Ad->>U: install MSI + token (out of band)
    U->>A: paste token
    A->>S: POST /agent/enroll {token, hostname, os, fingerprint, displays, agent_version}
    S->>S: verify hash/expiry/unconsumed → create Device(status=pending_consent)
    S-->>A: 201 {device_id, access, refresh, policy}
    A->>A: store credentials under DPAPI(LocalMachine)
    A->>U: show disclosure (policy.disclosure_text)  // FR-C1 — no capture yet
    U->>A: "I understand"
    A->>S: POST /agent/consent {policy_version, disclosure_sha256, local_time}
    S->>S: ConsentRecord + Device.status=active + AuditEvent
    S-->>A: 201
    A->>A: tray icon → recording; capture loop starts
```

### 4.5 Error contract

RFC 9457 `application/problem+json` with a stable machine `code`:

| HTTP | `code` | Agent behaviour |
|---|---|---|
| 400 | `validation_error` | Drop the item, log, emit a local diagnostic — never retry a malformed payload forever |
| 401 | `authentication_failed`, `authentication_required` | The server does not know this device's token (e.g. its database was reset). Discard the credentials and enrol again once — at startup or while running — keeping the spool; if the fresh token is refused too, stop visibly. Amended 2026-10-18, replacing the refresh-token rows C2 removed |
| 403 | `device_revoked` | Stop capturing, purge spool (FR-A3) |
| 403 | `cross_device_write` | Treat as a bug; log loudly, do not retry |
| 409 | `digest_mismatch` | Re-send all chunks once; on a second failure quarantine the item |
| 409 | `already_complete` | Delete the spool entry — success |
| 413 | `image_too_large` | Re-encode at lower quality once, else drop with a `SpoolOverflow`-style event |
| 429 | `rate_limited` | Honour `Retry-After`; keep spooling meanwhile |
| 451 | `consent_required` | Re-show the disclosure; do not capture |
| 507 | `server_storage_full` | Back off to the maximum interval, keep spooling, alert in the tray |

### 4.6 Classifier results endpoint (added 2026-10-17)

| Method | Path | Purpose | Spec |
|---|---|---|---|
| `POST` | `/classifier/results` | Save one classification on the matching `ImageAsset`. Called by AWS (an EventBridge Pipe), not by agents or people | FR-K1, FR-K4 |

Authenticated by a shared token in `X-Oversee-Token`, compared in constant time with a value
from the server's environment; no session, no CSRF, no device token. The body is
`{"result": {...}}`, the message in `server/ai/specs/aws-pipeline/spec.md` §6, and §6.1 there is
the full contract. The view matches the image by `sha256`, derives the top category from the
scores, saves, and answers within 5 seconds: `200` saved or image unknown, `401` bad token, `400`
unusable body, `500` could not save. Only `400` makes AWS drop a result, so it is reserved for a
message that can never be used.

---

## 5. Server implementation

### 5.1 Project layout

```
server/
  manage.py
  pyproject.toml                  # uv / hatch, ruff, mypy config
  oversee/
    settings/{base,dev,prod}.py   # django-environ; no secrets in the repo
    urls.py  asgi.py  wsgi.py
    logging.py                    # structlog JSON renderer, request-id processor
  apps/
    accounts/      # UserProfile, roles, SupervisorScope, scope resolution
    org/           # Organization, CapturePolicy (versioning), disclosure
    devices/       # Device, EnrollmentToken, DeviceCredential, Heartbeat, consent
    ingest/        # capture-group + upload views, chunk assembly, validation
    captures/      # CaptureGroup, Screenshot, ImageAsset, ActivityEvent, gap derivation
    review/        # review API, timeline assembly, guarded image serving, flags
    audit/         # AuditEvent, AccessLog, audit middleware, admin registration
    retention/     # purge job, RetentionRun, orphan reconciliation
    common/        # BlobStore, TaskRunner, phash, imaging, problem+json handler, pagination
web/                              # React review SPA
  src/{api,features/{roster,timeline,grid,lightbox,flags},components,lib}
  openapi/schema.json             # committed; the hand-written API contract
```

### 5.2 Ingest service

`apps/ingest/services.py` is the only writer of capture data. The flow on
`POST .../complete`:

1. Load the session `FOR UPDATE`-equivalent (SQLite: `BEGIN IMMEDIATE`); reject unless `open`.
2. Verify every chunk present (`received_mask` fully set).
3. Stream-assemble chunks into `tmp/` while computing SHA-256 incrementally — never load the
   whole image into memory.
4. Compare against `declared_sha256`; mismatch ⇒ discard chunks, reopen session, `409`.
5. Validate with Pillow: decodable, format in allowlist, dimensions sane, bytes ≤
   `max_image_bytes` (FR-S3). Open with a decompression-bomb guard
   (`Image.MAX_IMAGE_PIXELS`).
6. Compute `phash`; derive thumb (320px) and preview (1280px).
7. `os.replace()` the blob into `blobs/` (atomic within a filesystem), then a **single DB
   transaction**: upsert `ImageAsset` (bump `refcount`), set `Screenshot.asset` and
   `upload_state='complete'`, close the session, touch `Device.last_capture_at`.
8. If the transaction fails, the blob is left for `oversee_reconcile_blobs` to garbage-collect —
   an unreferenced file is recoverable; a row pointing at nothing is not. Order is deliberate
   (NFR-6).

Idempotency: step 7 is an upsert keyed on `sha256`, and the whole endpoint keyed on the client
group UUID, so any retry converges (FR-U6).

### 5.3 Authorization and audit

Two DRF permission classes carry the security model:

- `IsEnrolledDevice` — validates the device JWT, loads `Device`, rejects non-`active` status, and
  **binds `request.device`**. Every agent serializer derives `device` from `request.device`,
  never from the payload. A payload device id that disagrees is a `403 cross_device_write`
  security event (FR-S2).
- `HasDeviceScope` — resolves the supervisor's scope to a device id set once per request and
  filters every queryset through it. Object-level fetches use the same filtered queryset so an
  out-of-scope id yields `404`, not `403` (FR-R7).

Audit is not left to view authors:

- `AuditMiddleware` stamps a request id and actor into a context var consumed by `structlog` and
  by `AuditEvent.objects.record()`.
- Model-level `post_save`/`post_delete` receivers on `CapturePolicy`, `Device`,
  `SupervisorScope`, `UserProfile`, and `EnrollmentToken` emit audit events, so an Admin edit is
  logged as reliably as an API call.
- The image view's `AccessLog` write happens **before** the `FileResponse` is constructed and is
  committed in its own transaction, so a client disconnect mid-stream still leaves the access
  recorded.

### 5.4 Timeline assembly

`GET /review/devices/{id}/timeline` returns captures and gaps as one ordered list. Gaps are
*derived*, not stored: the service walks the day's `CaptureGroup` rows, and for each inter-capture
interval exceeding `capture_interval * 1.5` it consults `ActivityEvent` and `Heartbeat` to
attribute a cause — `idle`, `paused`, `blocked`, `offline`, `overflow`, `revoked`, or
`unexplained`. `unexplained` is rendered distinctly and is treated as a bug signal, not a normal
state ([`spec.md` §7 "Gap"](./spec.md#7-key-domain-concepts)).

### 5.5 Image serving

```python
# apps/review/views.py (shape, not final code)
def screenshot_image(request, pk, variant):
    shot = scoped_screenshots(request.user).select_related("asset").filter(pk=pk).first()
    if shot is None or shot.asset is None:
        raise Http404                      # FR-R7: no existence leak
    AccessLog.objects.create(...)          # FR-R2: before any bytes
    path = blob_store.path_for(shot.asset, variant)
    if settings.USE_PROXY_FILE_SERVING:    # prod
        return internal_redirect(path)     # X-Accel-Redirect / X-Sendfile
    return FileResponse(blob_store.open(path), content_type="image/webp")  # POC
```

Responses carry `Cache-Control: private, max-age=0, no-store` — caching a screenshot in a shared
proxy would defeat the audit trail.

### 5.6 Background work

`common/tasks.py` defines `TaskRunner` with an `InlineTaskRunner` (POC: run now, in-request) and
a `CeleryTaskRunner` stub (§12). Scheduled management commands:

| Command | Cadence | Does |
|---|---|---|
| `oversee_retention` | nightly 02:00 | Delete groups past `retention_days`, decrement `ImageAsset.refcount`, unlink files at zero, write `RetentionRun` + audit summary (FR-D4) |
| `oversee_reap_uploads` | hourly | Abort sessions open > 24h, delete their `tmp/` chunks |
| `oversee_reconcile_blobs` | weekly | Report/remove blobs with no `ImageAsset` row and rows with no file |
| `oversee_mark_offline` | every minute | Flip devices with no heartbeat for 3 intervals to offline (roster state only) |
| `oversee_stats` | every 5 min | Refresh roster counters and disk-usage gauge; reject ingest with `507` above 95% disk (R2) |

Scheduling is cron on Linux or Task Scheduler on Windows — documented in the deployment runbook,
not hidden in code.

### 5.7 Django Admin customization

Admin is for configuration and audit only. Concretely: `CapturePolicyAdmin` makes referenced
versions read-only and offers "clone to new version"; `EnrollmentTokenAdmin` shows the plaintext
token exactly once in a post-save message; `DeviceAdmin` adds `revoke` and `decommission`
actions with a confirmation page; `AuditEventAdmin` and `AccessLogAdmin` set
`has_add/change/delete_permission = False`; `ScreenshotAdmin` is **deliberately not registered** —
reviewing images goes through the audited review API, never through a raw Admin changelist.

---

## 6. Review SPA

Single-page React app served same-origin so the Django session cookie applies (`SameSite=Lax`,
`Secure`, `HttpOnly`; CSRF token read from the `csrftoken` cookie into `X-CSRFToken`).

| Concern | Approach |
|---|---|
| Data layer | TanStack Query against the generated TypeScript client (`openapi-typescript` + a thin fetch wrapper); cursor pagination via `useInfiniteQuery` |
| Roster | Polling at 30s; online/offline, last capture age, spool depth, pause badge |
| Timeline | Virtualized horizontal strip (`@tanstack/react-virtual`); thumbnails lazy-loaded with `loading="lazy"` and an `IntersectionObserver` prefetch window of ±1 screen; gap bands as labelled, keyboard-focusable segments |
| Lightbox | Preview variant on open, full variant on explicit "view full resolution" — so a casual hover never silently pulls full-resolution bytes and a full view is a distinct audited action |
| Filters | URL-synced query state, so a supervisor's view is shareable and reproducible in the audit log |
| Flags | Optimistic mutation with rollback on error |
| Visible accountability | A persistent footer note — "your views of screenshots are logged" — and an inline "N views" count on each screenshot (R4) |
| Accessibility | Full keyboard navigation of the strip (arrows/Home/End), visible focus rings, AA contrast, `prefers-reduced-motion` respected (NFR-12) |
| Build | Vite → `web/dist`, collected by `collectstatic`; `/` falls through to `index.html` |

---

## 7. Windows agent implementation

### 7.1 Project layout

```
client/
  Oversee.Agent/            # tray icon + keeper service; no windows (2026-10-13)
  Oversee.Core/             # capture, activity, policy, spool, uploader (no WPF reference)
    Capture/{IScreenSource,WgcScreenSource,BitBltScreenSource,WebPEncoder,PerceptualHash}
    Activity/{IdleDetector,ForegroundWatcher,SessionWatcher,DisplayTopologyWatcher}
    Policy/{PolicyClient,PolicyCache,EffectivePolicy}
    Spool/{SpoolStore,SpoolEntry,SpoolQuotaManager}
    Upload/{UploadCoordinator,ChunkedUploader,BandwidthLimiter,BackoffPolicy}
    Security/{DpapiCredentialStore,TokenManager}
    Consent/{DisclosureGate,ConsentReporter}
  Oversee.Api/              # NSwag-generated client from openapi/schema.json
  Oversee.Setup/            # WiX v4 MSI
```

`Oversee.Core` has no WPF dependency, so the whole capture pipeline can run headless, with no
desktop session (NFR-10).

### 7.2 Hosts and loops

Five `IHostedService` workers coordinated through bounded `Channel<T>`s:

| Worker | Responsibility |
|---|---|
| `PolicyWorker` | Poll `/agent/policy` with `ETag`; publish `EffectivePolicy`; on `device_revoked` trigger shutdown + spool purge |
| `ActivityWorker` | Idle (`GetLastInputInfo`), foreground (`WinEventHook` on `EVENT_SYSTEM_FOREGROUND`), session (`WTSRegisterSessionNotification`), topology (`WM_DISPLAYCHANGE`) → emits capture triggers and activity events |
| `CaptureWorker` | Consumes triggers, enforces `min_capture_gap`, grabs → encodes → hashes → writes spool. Single-threaded by design: no overlapping captures |
| `UploadWorker` | Drains the spool oldest-first, chunked and bandwidth-capped, with Polly backoff |
| `TelemetryWorker` | Heartbeats, flushes batched events, reports clock offset |

### 7.3 Capture pipeline

1. **Gate** — abort immediately if: no consent recorded (FR-C1), paused (FR-C5), idle (FR-P3),
   session locked/secure-desktop/disconnected (FR-P5), or device revoked (FR-A3).
2. **Enumerate displays** via `GetMonitorInfo`; the process is per-monitor-v2 DPI aware so
   bounds are physical pixels.
3. **Foreground context** — `GetForegroundWindow`, PID → process name and path, window title.
4. **Blocklist check** — process name or title regex match ⇒ emit a `suppressed_blocklist`
   placeholder group with no bytes (FR-C6). Regexes are compiled with a match timeout; a
   timeout is treated as a match (fail closed toward privacy).
5. **Grab** — `Windows.Graphics.Capture` per display into a `Direct3D11CaptureFramePool`; fall
   back to `BitBlt` + `PrintWindow` where WGC is unavailable. A capture yielding an all-black or
   zero-byte frame is discarded, not uploaded (FR-P5).
6. **Encode** — downscale to `image_long_edge_px`, WebP at `webp_quality` (FR-P7).
7. **Hash** — SHA-256 of the encoded bytes (upload digest) and a 64-bit DCT perceptual hash
   (dedup).
8. **Dedup** — Hamming distance ≤ `phash_dedup_distance` from the previous capture for the same
   display, and no keyframe due ⇒ spool metadata only with `duplicate_of` (FR-P6).
9. **Spool** — write the file, then insert the row, then `fsync` the SQLite WAL. Only after that
   does the uploader become eligible to see it (FR-U1).

Encoding runs on a worker thread with `ProcessPriorityClass.BelowNormal` and a `Stopwatch`
budget; a capture exceeding 2× `NFR-2` logs a performance warning so regressions surface.

### 7.4 Spool schema (client SQLite)

```sql
CREATE TABLE capture_group (
  id TEXT PRIMARY KEY,               -- UUIDv7, becomes the server PK
  captured_at_utc TEXT NOT NULL, captured_at_local TEXT NOT NULL, tz TEXT NOT NULL,
  reason TEXT NOT NULL, suppressed TEXT,
  fg_process TEXT, fg_path TEXT, fg_title TEXT, fg_display INTEGER,
  display_count INTEGER NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending',   -- pending|declared|uploading|done|quarantined
  server_group_declared INTEGER DEFAULT 0,
  attempts INTEGER DEFAULT 0, last_error TEXT, next_attempt_at TEXT
);
CREATE TABLE capture_image (
  id TEXT PRIMARY KEY, group_id TEXT NOT NULL REFERENCES capture_group(id) ON DELETE CASCADE,
  display_index INTEGER NOT NULL, bounds TEXT NOT NULL, scale REAL NOT NULL,
  is_foreground INTEGER NOT NULL,
  file_path TEXT, byte_size INTEGER, sha256 TEXT, phash INTEGER, duplicate_of TEXT,
  upload_session_id TEXT, chunks_acked INTEGER DEFAULT 0, chunk_count INTEGER
);
CREATE TABLE activity_event (
  client_event_id TEXT PRIMARY KEY, kind TEXT NOT NULL, occurred_at_utc TEXT NOT NULL,
  duration_seconds INTEGER, reason_text TEXT, payload TEXT, sent INTEGER DEFAULT 0
);
CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT);   -- policy LKG, consent state, clock offset
CREATE INDEX ix_group_pending ON capture_group(state, next_attempt_at);
```

Quota enforcement (FR-U4) runs after each insert: while `spool_bytes > max_spool_mb`, delete the
oldest `pending` group, accumulate a count, and emit one coalesced `spool_overflow` event per
minute with the dropped range — one event per dropped image would itself flood the queue.

### 7.5 Uploader

- Oldest-first, one group at a time; images within a group may upload concurrently up to 2.
- `BandwidthLimiter` is a token bucket around the chunk write stream (FR-U5);
  `NetworkInformation` + `ConnectionCost` drives metered deferral.
- Backoff: `min(1s * 2^attempts, 300s)` with full jitter, persisted in `next_attempt_at` so a
  restart does not reset a storm (FR-U3).
- After 10 consecutive failures on one item it is `quarantined` (kept, not deleted) and surfaced
  in the tray diagnostics — so a single poison payload never blocks the queue head.
- Chunk acknowledgement is persisted per chunk, which is what makes resume survive a crash and
  not just a socket drop (FR-U2).

### 7.6 Credential storage

`ProtectedData.Protect(..., DataProtectionScope.LocalMachine)` over a JSON blob in
`%ProgramData%\Oversee\credentials.dat`, ACL'd to `SYSTEM` + `Administrators` + the installed
user. `LocalMachine` scope (not `CurrentUser`) so a per-machine install survives user profile
changes; the ACL, not the scope, is the confidentiality boundary. Tokens are never logged, never
written to the spool, and never passed as command-line arguments (NFR-8).

### 7.7 Tray UX

| State | Icon | Tooltip |
|---|---|---|
| Recording | solid, filled | "Monitoring active — last capture 14:32:05" |
| Paused | hollow, amber | "Paused — resumes in 12:41" |
| Offline (spooling) | solid + arrow badge | "Monitoring active — 143 captures queued" |
| Needs attention | red badge | "Re-enrollment required" / "Consent required" |
| Capture flash | 2s brighten | — (FR-C3) |

Menu: **What is being monitored** (renders `disclosure_text` + effective policy),
**My recent captures** (FR-C4), **Pause monitoring…** (FR-C5), **Diagnostics** (spool depth, last
error, device id), **About**. There is no "exit" or "disable" item — stopping monitoring is an
administrator action, while pause is the user's bounded, logged alternative.

---

## 8. Security design

| Threat | Control |
|---|---|
| Stolen enrollment token | Single-use, 48h expiry, hash-at-rest, IP-throttled endpoint, consumption audited (FR-A1) |
| Stolen device credential | 15-min access tokens; rotating refresh with reuse detection that revokes the device (FR-A2) |
| Rogue agent writing for another device | `request.device` binding; payload device ids ignored; mismatch = audited security event (FR-S2) |
| Supervisor viewing out-of-scope data | Scope-filtered querysets for list *and* detail; `404` on out-of-scope ids (FR-R7) |
| Unlogged screenshot access | `AccessLog` written before bytes in its own transaction; media never statically served (FR-R2) |
| Tampering with the audit trail | Append-only model, Admin add/change/delete disabled, `on_delete`-blocking DB trigger (FR-D3) |
| Malicious image payload (decompression bomb, polyglot) | Size cap pre-decode, `MAX_IMAGE_PIXELS` guard, format allowlist, re-encode on ingest so the stored blob is server-produced (FR-S3) |
| Path traversal via digest-derived paths | Paths derived only from validated 64-hex SHA-256; no client-supplied path component ever reaches the filesystem |
| TLS downgrade / interception | TLS 1.2+ enforced client-side, no certificate-override UI, optional SPKI pinning (NFR-7) |
| Secret leakage via logs | `structlog` redaction processor keeps token-shaped strings out of log output (NFR-8) |
| CSRF on review mutations | Session auth + `X-CSRFToken`; DRF `SessionAuthentication` enforces it |
| Brute-force login | `django-axes` lockout; `auth.login_failed` audited (FR-D3) |
| Disk exhaustion as a denial path | `507` above 95% disk, agent backs off and keeps spooling rather than dropping (R2) |

Two controls are explicitly **deferred** and recorded as production gaps, not silently skipped:
at-rest encryption of blobs, and signing of audit-log entries. Both are in §12.

---

## 9. Observability

- **Logs** — `structlog` JSON to stdout; every line carries `request_id`, `device_id` (when
  applicable), `actor_id`, `route`, `latency_ms`. The agent writes rolling JSON logs to
  `%ProgramData%\Oversee\logs\` with 7-day retention, same field names, plus the `X-Request-Id`
  it sent — so one capture is traceable across both sides.
- **Health** — `/healthz` (process up) and `/readyz` (DB writable, `MEDIA_ROOT` writable, disk
  below threshold). The reverse proxy checks `/readyz`.
- **Counters** — exposed on an admin-only `/api/v1/review/stats` endpoint and rendered on an
  Admin dashboard panel: captures/hour, bytes/hour, upload failures by code, devices offline,
  mean spool depth, p95 ingest latency, disk free, open upload sessions, unexplained-gap count.
- **Alerts (POC: email to admins)** — device offline > 1h during its working window, refresh-token
  reuse, disk > 85%, retention run failed, `unexplained` gaps appearing, ingest 5xx rate > 1%.

---

## 10. Verification

This is a local tool for one operator and a handful of machines. It has no automated test suite
and no CI — both were removed from the project at the owner's instruction (see
[`constitution.md` P7](./constitution.md#p7--tests-are-the-acceptance-criteria) and the amendment
log, and `plan.md` §2).

A change is verified by running the type checker and linters (`ruff check`, `mypy`), the Django
self-checks (`manage.py check` and `manage.py makemigrations --check`), and building the client
with warnings as errors (`dotnet build`, `dotnet format --verify-no-changes`) — then by watching a
real agent against a real server actually do the thing. That last step is the one that matters: it
is the only check standing between a change and a wrong statement about somebody's working day.
Because there is no schema test, a change to a request or reply is matched on both sides by hand.

---

## 11. Deployment (POC)

```
docker compose up          # app + nginx; SQLite and MEDIA_ROOT on named volumes
```

| Service | Notes |
|---|---|
| `app` | Gunicorn (sync, 4 workers) + WhiteNoise for SPA assets; `MEDIA_ROOT` on a volume |
| `proxy` | nginx: TLS termination, `client_max_body_size 8m`, `X-Accel-Redirect` location for `MEDIA_ROOT`, `/readyz` health check |
| `scheduler` | Minimal cron container running the §5.6 management commands |

Volumes: `oversee-db` (SQLite + WAL), `oversee-media` (blobs). Both must be on the same
filesystem as `tmp/uploads` so blob promotion is an atomic `os.replace()`.

Key environment variables: `OVERSEE_SECRET_KEY`, `OVERSEE_ALLOWED_HOSTS`,
`OVERSEE_DB_PATH`, `OVERSEE_MEDIA_ROOT`, `OVERSEE_MAX_DISK_PCT` (default 95),
`OVERSEE_DEVICE_ACCESS_TTL` (900s), `OVERSEE_DEVICE_REFRESH_TTL` (30d),
`OVERSEE_USE_PROXY_FILE_SERVING`, `OVERSEE_ADMIN_ALERT_EMAILS`.

Backups: nightly `sqlite3 .backup` plus an `rsync` of `MEDIA_ROOT`; the runbook includes a
documented restore drill, because an untested backup is not a backup.

### 11.1 Agent deployment

MSI, per-machine, `ALLUSERS=1`. Silent install with the enrollment token as a property:
`msiexec /i Oversee.msi /qn ENROLL_TOKEN=xxxx` for fleet rollout; interactive install prompts for
it. The MSI registers a logon task per user (not a service — §1.1), and uninstall removes
binaries, spool, and credentials and calls `/agent/decommission` (FR-L3).

---

## 12. Production migration path

The POC's shortcuts are deliberately confined behind four seams. Crossing the 20-device ceiling
([`spec.md` NFR-5](./spec.md#6-non-functional-requirements)) means:

| Change | Effort | Enabled by |
|---|---|---|
| SQLite → **PostgreSQL 16** | Low | No SQLite-specific SQL in app code; FTS5 title search is the one adapter to swap (→ `pg_trgm` GIN) |
| Local FS → **S3 / MinIO** | Low | `BlobStore` interface; `X-Accel-Redirect` becomes a short-lived presigned URL, with the `AccessLog` write still preceding URL issuance |
| Inline tasks → **Celery + Redis** | Low | `TaskRunner` seam; thumbnailing and retention move to workers unchanged |
| Single host → **horizontal app tier** | Medium | Already stateless apart from `MEDIA_ROOT`, which S3 removes; sticky sessions not required since chunk state lives in the DB |
| **At-rest encryption** of blobs | Medium | Per-asset AES-256-GCM key wrapped by a KMS key; decrypt in the serving path. Deferred in the POC (§8) |
| **Signed audit log** | Medium | Hash-chained `AuditEvent` rows with periodic anchoring, so tampering is detectable rather than merely disallowed |
| **Multi-tenancy** | Medium | `Organization` FK is already on every root model; add a request-scoped tenant filter and per-tenant blob prefixes |
| **SSO / SCIM** for supervisors | Medium | `django-allauth` SAML/OIDC; roles mapped from IdP groups |
| Thumbnails at the edge | Low | Derived variants are already separate blobs; front with a CDN that honours `private` caching rules |

**Temporary demo on Render (added 2026-10-17).** The server can also run on Render with no
persistent disk and no PostgreSQL (`server/Dockerfile`, `server/deploy/render-demo.md`). The
SQLite database, `MEDIA_ROOT` and `AGENT_DIST_ROOT` then live inside the container, so every
deploy or restart wipes all data, including the audit log, and the start recreates only the
organisation and the admin login. This is a shortcut beyond the POC's: it is acceptable only
for a demo with no real monitoring data. It sits behind the same seams as the rows above
(`OVERSEE_DB_PATH`, the `BlobStore` interface, `OVERSEE_AGENT_DIST_ROOT`), and leaving it means
a persistent disk, or PostgreSQL plus S3 storage.

Non-goals in [`spec.md` §3](./spec.md#3-non-goals-explicitly-out-of-scope) do **not** become
goals at scale. They stay out.
