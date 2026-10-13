# Oversee — a learner's guide to how it works

You're new, and you want to understand everything in this project: the technologies, the
patterns, and the small tricks that make it hold together. This guide walks through all of it in
plain language. Read it next to the code — every section names the files it talks about, so you
can open them and see the real thing.

The project has two halves. A **Django server** (Python) receives screenshots and shows them to a
supervisor. A **Windows agent** (C#, .NET 10) runs on each developer's PC, takes the screenshots,
and uploads them. They talk over a small HTTP API. We'll do the server first, then the browser
pages, then the agent, then the Windows and networking knowledge you need to run it, and finally
the debugging methods and the handful of ideas that show up again and again.

A note before you start: the single most useful habit in this codebase is asking **"what happens
when this goes wrong?"** Almost every design choice here is an answer to that question.

---

## 0. How the project is organised: spec before code

Open `specs/`. Before any feature is built, it is written down: `constitution.md` holds rules that
can't be traded away for speed, `spec.md` lists what the system must do, `design.md` says how it's
built, and `tasks.md` breaks it into steps. The rule (constitution P8) is **amend the spec first,
then write the code**.

Why bother? Because six months later nobody remembers *why* a thing was done a certain way, and a
reason you can't find is a reason that gets "fixed" by accident. When we removed a security check
to make an office install simpler, we didn't just delete code — we added a dated row to the
constitution's amendment log saying what we gave up and why. That log is the project's memory.

**Lesson:** code tells you *what*; a written decision tells you *why*. Keep the why somewhere it
won't get lost.

---

## 1. The Django server

### 1.1 Settings split: dev vs prod never share a default

Look at `server/oversee/settings/`. There's `base.py` (shared), `dev.py` (your laptop), and
`prod.py` (the real deployment). `dev.py` has a fixed throwaway `SECRET_KEY` and `ALLOWED_HOSTS =
["*"]`; `prod.py` reads both from the environment **with no default**, so if you forget to set
them in production the process refuses to start.

The trick is that insecure convenience never leaks into production, because production shares *no
defaults* with development. A missing secret is a loud crash, not a silent fallback to something
unsafe.

### 1.2 SQLite, made to survive concurrency

We use SQLite (a single file) instead of a full database server, because this is a
proof-of-concept for ten machines. SQLite's reputation for "database is locked" errors under
concurrent writes is real, so look at the `OPTIONS` in `base.py`:

- `journal_mode=WAL` (write-ahead logging) lets readers and one writer work at the same time.
- `busy_timeout=5000` tells SQLite to wait 5 seconds for a lock instead of failing instantly.
- `transaction_mode=IMMEDIATE` takes the write lock at the *start* of a transaction, not halfway
  through, which avoids a class of deadlock.

**Lesson:** the default settings of a tool are chosen for the common case, not yours. When several
agents upload at once, the defaults bite — so you change them on purpose and write down why.

### 1.3 The API: Django REST Framework, deny by default

The agent's endpoints live under `/api/v1/agent/` (see `server/apps/devices/urls.py` and
`views.py`). They're built with Django REST Framework (DRF). Two ideas matter:

**Deny by default.** In `base.py`, `REST_FRAMEWORK` sets the default permission to
`IsAuthenticated`. A view has to *opt in* to being public, never the other way round. Enrolment
is the one public endpoint, and it says so explicitly (`authentication_classes = ()`).

**Authentication is attached per view, not globally** (`server/apps/devices/api.py`). If every
view in the project accepted a device token, a mistake in one place would let a stolen agent
credential reach the dashboard. By opting in only where agents actually call, the blast radius of
a mistake stays small.

### 1.4 How a device proves who it is

Read `server/apps/devices/auth.py` — it's short and beautifully commented. A device gets one
**opaque random token** at enrolment (48 random bytes). The server stores only its SHA-256
*digest*, never the token itself, and checks it against the database on every request.

Two teaching points:
- **Store the hash, not the secret.** If someone steals a copy of the database, they still can't
  authenticate, because they only have hashes.
- **The design was deliberately simplified.** There used to be short-lived JWTs with refresh
  rotation (which can *detect* a stolen token). The comment explains they dropped it because the
  agent-side code was too delicate for the benefit. In exchange, revocation became *immediate* (a
  token is checked against the DB every time, so withdrawing a device locks it out on the next
  request). Every security choice is a trade; the good ones are written down.

### 1.5 Roles and permissions

`server/apps/accounts/permissions.py` defines two decorators: `@admin_only` and
`@supervisor_only`. The roles don't overlap on purpose — an administrator manages accounts and
never reads screenshots; a supervisor reads screenshots and never touches accounts.

Notice three small, sharp decisions:
- The decorator raises `PermissionDenied` (403) rather than redirecting to the login page.
  Someone on the wrong page is already signed in, so bouncing them to login would look like their
  session broke.
- Every protected page is also `@never_cache`. Without that header, a browser can show a cached
  page of accounts after someone signs out and presses Back.
- The decorator's type hint (`TypeVar` bound to `HttpResponseBase`) is there so it can wrap the
  view that streams image bytes, which returns a `FileResponse` (not a plain `HttpResponse`).

### 1.6 Watching the watchers: the audit log and AccessLog

Two transparency guarantees are load-bearing (constitution P2). First, **the audit log is
append-only** — there's no code path that edits or deletes a row (`server/apps/audit/`). Second,
**every time a supervisor views a screenshot, a row is written *before* the image bytes are
sent** (`server/apps/review/views.py`, `screenshot_image`).

That ordering is the whole trick. If you wrote the log row *after* serving the bytes, then a view
that crashed halfway would serve a screen with no record that it happened — exactly the moment the
record matters most. "Log first, act second" is a pattern worth keeping.

### 1.7 Content-addressed blob storage

Screenshots are stored on disk named by their **SHA-256 digest**, not by a filename
(`server/apps/captures/`, the `ImageAsset` model and blob store). This is called content
addressing, and it buys you three things for free:

- Two identical images are stored once (same content → same hash → same file).
- The bytes behind a link can never silently change (the name *is* the content).
- Retries are safe: uploading the same image twice writes the same file.

### 1.8 Idempotency, and a real race we fixed

"Idempotent" means doing something twice has the same effect as doing it once. The agent retries
uploads, and when the server comes back after being down, it drains a backlog — so the *same*
screenshot can arrive twice, at nearly the same moment.

Look at `store_capture` in `server/apps/captures/services.py`. It first checks "does this already
exist?" and returns early if so. But that check is **not a lock** — two requests can both pass it
and then both try to INSERT the same row, and the second hits a `UNIQUE constraint failed` error,
which surfaced as a 500 and lost the upload. The fix was to use `get_or_create`, which collapses
the race into one row and hands the loser the existing one, and to increment the image's reference
count **only on a real insert** so a lost race doesn't over-count.

**Lesson:** "check, then act" is a race whenever two things can run at once. The database's own
uniqueness constraint is the real referee; write your code so losing the race is a normal, handled
outcome, not a crash.

### 1.9 Finding the real client IP (and why it's dangerous to trust)

`server/apps/audit/middleware.py` has `client_ip()`. The only address the server truly observes is
`REMOTE_ADDR`. Everything in the `X-Forwarded-For` header was written by something upstream, and
the parts nearest the client can be *invented by the client*. So we ignore that header unless
`OVERSEE_TRUSTED_PROXY_HOPS` says how many of our own proxies add to it, and then trust only the
entry our outermost proxy saw.

Get this wrong and a supervisor could choose the IP address recorded against their own screenshot
views. **Lesson:** headers are input from strangers. Trust only what your own infrastructure
wrote.

### 1.10 ETags and 304: don't resend what hasn't changed

Agents poll the server for their capture policy every few minutes. Re-sending the whole policy
each time is waste. So the policy view (`server/apps/devices/views.py`, `PolicyView`) returns an
**ETag** — a short fingerprint of the policy. The agent sends it back as `If-None-Match`; if
nothing changed, the server replies `304 Not Modified` with no body. See `policy_etag` in
`services.py` — it deliberately includes the per-device capture interval, so changing one
developer's interval invalidates only their cache.

### 1.11 Structured logging and the audit "context"

Logs here are JSON (`structlog`), so a machine can read them. Each request carries a `request_id`
that threads through every log line, so you can follow one request end to end.

There's a subtle problem: the code that writes an audit row is several function calls away from
the HTTP request that caused it. Threading "who is acting" through every function would mean every
caller could forget. The solution is a **context variable** (`server/apps/audit/context.py`): the
acting user and their IP are set once per request by middleware and read wherever a row is
written. We reused this to record each device's IP — `note_device_ip` just reads the IP the
middleware already worked out, so there's one answer rather than two that could disagree.

### 1.12 CSRF and friendly error pages

CSRF protection stops a malicious site from submitting a form to your server as you. Django does
it with a token in the form plus a matching cookie; it rotates the token when you log in. That
means an old browser tab can hold a stale token and get a scary "CSRF verification failed" page.

We set `CSRF_FAILURE_VIEW` (`server/oversee/settings/base.py` → `apps/common/views.py`) to render
a calm "this form expired, open it again" page instead, and added themed `403/404/500` templates
under `server/templates/`. **Lesson:** an error the user can hit is part of your product. Make it
say what happened and what to do, in your own voice.

---

## 2. The browser pages (server-rendered HTML + a little JavaScript)

There's no big frontend framework here. Pages are Django templates, with small, dependency-free
JavaScript for the interactive bits. This is "progressive enhancement": the HTML works, and the JS
makes it nicer.

### 2.1 Theming with CSS custom properties

Every page shares a palette defined as CSS variables (`--void`, `--cyan`, …). Change one variable
and the whole look shifts. The pages are theme-aware and use a neon-on-dark design with two
typefaces. The calendar on the Screenshots page is a hand-built widget with a frosted-glass look
(`backdrop-filter`) — worth reading `screenshots.html` to see how much you can do with plain CSS.

### 2.2 Live refresh without reloading — and a bug that teaches a lot

The Screenshots page updates itself as new captures arrive. It doesn't reload; it **polls a tiny
count** endpoint, and only when the count changes does it fetch the page and swap the part that
changed into the DOM (`screenshots.html`, the `swap()` function). Polling a 20-byte count is cheap;
re-fetching 200 screenshots every 30 seconds to learn nothing changed is not.

Here's the bug we fixed, because it's a perfect lesson. The screenshot **viewer** (the lightbox
that opens when you click a thumbnail) was a `<div>` plus a `<script>` that grabbed references to
those elements once, at load. But the viewer lived *inside* the region the refresh replaced. So
every time the page refreshed itself, it swapped out the viewer's elements, the script's saved
references pointed at detached nodes, and clicking did nothing.

The fix: wrap only the frames in an inner `#sheet-frames` and swap *that*, leaving the viewer
untouched. **Lesson:** if JavaScript holds a reference to a DOM element and something later
replaces that element, the reference is now pointing at a ghost. Keep long-lived UI out of the
regions you rebuild.

### 2.3 Delegated events

The viewer's click handler isn't attached to each thumbnail — it's attached once to the whole
document and asks "did the click land on a thumbnail?" (`event.target.closest("a.shot")`). This is
**event delegation**, and it's why thumbnails inserted by the live refresh are clickable without
re-wiring anything.

### 2.4 Rolling windows and relative time

The page opens on the **last 24 hours** rather than the calendar day, because at 9am a calendar
day is nearly empty and at midnight it resets and hides the evening. The calendar is still there
for older history. And the timeline labels read "an hour ago", "2 hours ago" (`naturaltime`),
because clock times that wrap past midnight ("15:00 … 03:00 … 15:00") read as nonsense on a
rolling window. **Lesson:** show time the way the reader is actually thinking about it.

---

## 3. The Windows agent (C#, .NET 10)

This is where the genuinely tricky Windows programming lives. Take it slowly.

### 3.1 One exe that carries its own runtime

The agent is published as a **self-contained, single-file** executable (~170 MB). "Self-contained"
means it bundles the entire .NET runtime, so a developer's PC needs nothing installed.
"Single-file" means it's one `.exe`, not a folder of DLLs.

These settings live in `client/Oversee.Agent/Oversee.Agent.csproj`, **baked into the project file
on purpose**: `RuntimeIdentifier`, `SelfContained`, `PublishSingleFile`, and
`IncludeNativeLibrariesForSelfExtract`. We learned this the hard way — when the flags were only on
the command line, a plain `dotnet publish` produced a tiny launcher that needed sibling DLLs, and
the download (which ships only the exe) crashed on every machine with "the application to execute
does not exist". The last flag matters specifically for WPF: without it the app dies with a
`DllNotFoundException` the moment it creates a window.

**Lesson:** if a build needs a magic flag to be correct, put the flag where it can't be forgotten
(the project file), not in a command someone will eventually run without it.

### 3.2 Baking configuration into the exe

The agent needs to know its server address. Originally it read a `config.json` file next to the
exe — but a developer could edit that file. So now the address is **compiled into the build**
(`-p:OverseeServerUrl=…`) and read back at runtime.

The trick is in `client/Oversee.Core/Oversee.Core.csproj` and `AgentConfiguration.cs`: the build
turns the property into an **assembly metadata attribute**, and the code reads it via **reflection**
(`Assembly.GetCustomAttributes<AssemblyMetadataAttribute>()`). Reflection is "code inspecting
itself at runtime", and it's the right tool here because a single-file build has no separate file
to open. The config file still works as a fallback for local development.

### 3.3 One program, three jobs

Open `client/Oversee.Agent/EntryPoint.cs`. The same exe behaves as three different programs
depending on how it's started:

- Started by the Windows **Service Control Manager** → it's the *keeper* service (no window).
- Double-clicked by a person, not yet installed → it *installs* itself (asks for admin via UAC).
- Launched with the `agent` argument → it's the *agent* that shows the tray icon and captures.

The `Main` method checks `WindowsServiceHelpers.IsWindowsService()` and the command-line argument
to decide. We even wrote a **custom entry point** (`<StartupObject>`) instead of letting WPF
generate one, because WPF would start its window system before we could make this decision, and
the service must never create a window.

### 3.4 Why there's a SYSTEM "keeper" service

A standard user can open Task Manager and kill a program running as themselves. To make the agent
hard to stop, a **Windows Service running as LocalSystem (SYSTEM)** — the "keeper" — supervises
it. A standard user cannot stop a SYSTEM service. The keeper's job is to keep the agent alive and
to obey the supervisor's stop/resume command (which it polls from the server).

### 3.5 The hardest trick: launching a window from a service

A Windows Service runs in "session 0", which has no desktop — so a service can't just start a
program that shows a tray icon. Getting a UI onto the logged-in user's screen from session 0 is a
specific dance (`client/Oversee.Agent/Keeper/SessionAgent.cs`):

1. `WTSQueryUserToken` — get the security token of whoever is signed in at the console.
2. `DuplicateTokenEx` — turn it into the kind of token the next call needs.
3. `CreateEnvironmentBlock` — give the new process that user's environment, not SYSTEM's.
4. `CreateProcessAsUser` with the desktop set to `winsta0\default` — start the agent **as that
   user, on their desktop**, so the tray icon actually appears.

This is real Win32 interop: C# calling into the Windows API through `[DllImport]` declarations (see
the `NativeMethods` files). It's fiddly and every step can fail, which is why each one is logged.

### 3.6 Protecting secrets on disk — and the bug that broke Windows 10

The agent stores its device token encrypted with **DPAPI** (Windows' Data Protection API) at
`LocalMachine` scope, in a file locked down by an **ACL** (access control list). Read
`client/Oversee.Core/Security/ProtectedFile.cs` — the comments are a short course in itself.

Why machine scope and not user scope? So the file can be decrypted even when no user profile is
loaded (a service starting before anyone signs in). The catch the comment calls out: machine-scope
DPAPI will decrypt for *anything* on the box, so **the ACL is what actually restricts access**.

And here's the bug we hit, which is the best teaching story in this whole project. The file's ACL
allowed only **SYSTEM and Administrators**. But remember section 3.5 — the agent runs **as the
signed-in user** (so its tray icon shows). On the owner's machine that user is the built-in
Administrator (a full admin token), so it could read the file and everything worked. On the
developers' machines the user is an ordinary account — so the agent **couldn't read the token it
had just written**, re-enrolled on every run, and never monitored.

It looked like a "Windows 10 problem". It wasn't. It was "works on my machine" in its purest form:
the owner's account had a privilege the developers' accounts didn't. The fix was to also grant the
`INTERACTIVE` group (anyone signed in at the keyboard) read/write on the file. That's a security
trade — the monitored person can now read their own device token — so we wrote it into the spec
(NFR-8) with the reasoning.

**Lessons, and there are several:**
- "Works on my machine" usually means your machine has a permission, a file, or a tool the target
  doesn't. When something fails only on other machines, compare *identities and permissions* first.
- A UAC detail bites here: even a local administrator normally runs with a *filtered* (non-admin)
  token unless they explicitly elevate. So "make the developer an admin" would **not** have fixed
  it. The built-in Administrator account is special (filtering off), which is exactly why it
  worked for the owner and misled everyone.
- We diagnosed it with facts, not guesses: we checked the running process's **owner** and the
  file's **ACL** directly, and read the audit log to see the device **re-enrolling**. That
  evidence named the cause in one step.

### 3.7 Durability: never lose an acknowledged capture

The agent writes each screenshot to a local **spool** (a small SQLite database plus image files)
*before* trying to upload, and deletes the spool entry only after the server confirms with a 2xx
(constitution P5). If the network is down, captures pile up locally and upload later — which is
exactly the "backlog drain" you saw flood the server when it came back. **Lesson:** write it down
locally before you depend on the network, and only forget it once someone acknowledged it.

### 3.8 Workers and hosting

Inside the agent, the capture loop, the uploader, the policy poller, the activity tracker, and the
heartbeat are separate **hosted services** (`Microsoft.Extensions.Hosting`). They live in
`Oversee.Core` with **no reference to WPF**, which is enforced so the whole pipeline can run
headless. The order of startup matters: the agent fetches its policy *once* before any worker
starts, so nothing ever captures under rules nobody approved.

### 3.9 The journey of one screenshot — and how it compares to axios

You asked the best possible question: in React you'd write `axios.post(url, data)` and you're done,
so what's the equivalent here? The answer is that **the sending part is almost the same — it's the
*getting the pixels* part that's completely different**, because a desktop app can read the whole
screen and a browser deliberately cannot.

Here's the full life of one screenshot, in order.

**Step 1 — capture the pixels (the part a browser can't do).** This is pure Windows graphics
programming, in `client/Oversee.Core/Capture/BitBltScreenSource.cs`. "BitBlt" means *bit-block
transfer* — copying a rectangle of pixels from one place to another. The sequence is:

1. `GetDC(IntPtr.Zero)` — ask Windows for a handle to the **screen's device context**, which is
   roughly "a drawing surface representing the whole desktop".
2. `CreateCompatibleDC` + `CreateDIBSection` — make an in-memory surface and a raw pixel buffer to
   copy into. The buffer is "top-down 32-bit BGRA" (a specific pixel layout) so no conversion is
   needed later.
3. `BitBlt(..., SrcCopy | CaptureBlt)` — the actual copy, screen → memory. `CaptureBlt` is included
   so menus and tooltips (which live in "layered windows") aren't missing from the shot.
4. `Marshal.Copy` — copy the pixels out of unmanaged memory into a normal C# `byte[]`.
5. A `finally` block releases every Windows handle. If you leak one handle per capture, after weeks
   of one-a-minute the process runs out and dies — so cleanup isn't optional.

Notice two bugs the comments record, both found by *looking at the output* rather than reasoning:
a positive bitmap height gives an upside-down image, and BitBlt doesn't set the transparency
channel, so without forcing every pixel opaque you upload a perfectly valid, perfectly invisible
screenshot. A browser can't do any of this — `navigator.mediaDevices.getDisplayMedia()` is the
closest it has, and it must *ask the user's permission* every time. An installed agent reads the
screen directly, which is exactly why this product is a desktop app and not a web page.

**Step 2 — shrink it.** Raw pixels are huge (width × height × 4 bytes). `WebPEncoder` compresses
the buffer into a **WebP** image — a few hundred KB instead of many MB.

**Step 3 — save it locally first.** Before any network call, the WebP is written to the **spool** on
disk (a small SQLite database plus the image file). This is the durability rule from §3.7: if the
upload fails, the capture is safe and will be retried.

**Step 4 — send it (this is your axios moment).** `OverseeServer.UploadCaptureAsync` in
`client/Oversee.Core/Upload/OverseeServer.cs` does the HTTP POST. In C#, the tool that makes HTTP
requests is **`HttpClient`** — it *is* the axios of this world. Because we're sending an image file,
the body is `multipart/form-data` (the same encoding an HTML `<input type="file">` uses), built with
`MultipartFormDataContent`: fields like `group_id`, `captured_at`, `sha256`, `display_index`, and
the image bytes themselves. It's `POST`ed to `/api/v1/agent/captures` with the device's **Bearer
token** attached. Side by side:

```js
// React / browser
const form = new FormData();
form.append("sha256", digest);
form.append("image", webpBlob, "shot.webp");
await axios.post("/api/v1/agent/captures", form, {
  headers: { Authorization: `Bearer ${token}` },
});
```

```csharp
// C# agent — same HTTP, different language
var form = new MultipartFormDataContent();
Field(form, "sha256", digest);
form.Add(new ByteArrayContent(webp), "image", "shot.webp");
// (the wrapper attaches "Authorization: Bearer <token>" for you)
await _http.PostAsync("/api/v1/agent/captures", form, cancellationToken);
```

They are the *same HTTP request* on the wire. `axios` and `HttpClient` are both just HTTP clients;
the server can't tell which one called. The wrapper around `HttpClient` here adds two small things
on every request: the Bearer token, and turning the server's refusal codes into typed results the
workers act on (for example, "digest mismatch → send it again", "device revoked → stop").

**Step 5 — only now forget it.** When the server answers `2xx`, the uploader deletes the spool entry.
Not before — a capture is only "done" once someone acknowledged it.

**Step 6 — the server stores it.** `CaptureUploadView.post` (`server/apps/captures/views.py`)
verifies the SHA-256, saves the bytes under their digest (content addressing, §1.7), and writes the
`Screenshot` row — idempotently (§1.8), so a retried upload is never a duplicate or a crash.

So the one-line summary: **capturing the screen is Win32 graphics code that only an installed app
can run; sending it is an ordinary `multipart/form-data` POST that `HttpClient` makes exactly the
way `axios` would.**

---

## 4. Windows and networking you actually need

A lot of this project's "bugs" were really the operating system and the network behaving exactly
as designed. Learning these will save you days.

### 4.1 Private IPs, NAT, and why "just use my IP" fails

The address your PC shows you (like `192.168.x.x`) is a **private** address, visible only on your
local network. Your router has one **public** address, and it uses **NAT** (network address
translation) to share it — which means incoming connections from the internet are dropped unless
you set up "port forwarding", and some ISPs make even that impossible. So a server on your home PC
is not reachable from the internet "just by its IP". Inside one office LAN, though, machines *can*
reach each other by private IP — which is the setup this project uses.

### 4.2 localhost vs the LAN address, and binding

`runserver 0.0.0.0:8000` binds to **all** network interfaces; `runserver 192.168.1.50:8000` binds
to only that one. We hit a confusing moment where the server was bound to the LAN IP only, so
`localhost:8000` didn't respond at all. Bind to `0.0.0.0` and both work. And on the server's own
machine, prefer `http://localhost:8000` — loopback never leaves the machine, so a VPN can't
interfere with it.

### 4.3 Why a VPN broke things (Astrill)

When a VPN is on, it can route *all* your traffic out through the VPN — including traffic meant for
your own office LAN. That's why the browser couldn't reach `192.168.154.158` while PowerShell
could, and it's why the IP-based "recognise each PC" feature gets confused (through a VPN the
server sees the VPN's address, not each developer's). The fix for a LAN is Astrill's "allow local
network access" setting; the deeper lesson is that **a VPN is a general internet tool, not a
private network between your own machines** (for that you'd use a mesh VPN like Tailscale).

### 4.4 HTTPS, certificates, and the LAN exception

The agent refuses to send screenshots over plain `http` to a public server, because that puts the
images and the access token on the internet in the clear. For an office LAN with no certificate,
we relaxed that to allow `http` **only to private addresses** (`AgentOptions.IsAcceptableTransport`
in `client/Oversee.Core/Hosting/AgentOptions.cs`), while still refusing plain http to any public
host. Encryption on a trusted LAN is a choice with a real trade, so again — it's written into the
spec (NFR-7).

### 4.5 The firewall

Even when the server is bound correctly, Windows Firewall blocks incoming connections to a port
unless a rule allows it (`New-NetFirewallRule … -LocalPort 8000`). "Listening but unreachable"
usually means the firewall.

### 4.6 SmartScreen, Smart App Control, and code signing

Windows distrusts programs it hasn't seen signed by a known publisher:
- **SmartScreen** (Windows 10 and 11) shows a blue "Windows protected your PC" box for an unsigned
  download; you click *More info → Run anyway*.
- **Smart App Control** (Windows 11 **only**) is stricter and can block outright with no "run
  anyway". It's a one-way switch; turning it back on needs a Windows reset. It even blocked the
  developer's downloaded Python at one point.
- The real fix for both is **code signing** (buying a certificate and signing the exe). This
  project chose not to, so the trade is telling people how to click past SmartScreen, and turning
  Smart App Control off where it's enforcing.

Knowing which feature you're facing matters: the user suspected Smart App Control on Windows 10,
but it doesn't exist there — and the agents had clearly run anyway, because they'd enrolled. That
single fact (a blocked exe can't enrol) ruled out the whole theory.

---

## 5. How we actually debug things here

The bugs in this project were found by gathering evidence, not by guessing. The methods are worth
copying:

- **Make the computer tell you the truth.** For the "can't enter any page" scare, we used Django's
  **test client** with `force_login` to load each page as each role and saw plain 200s and
  intentional 403s — proving the server was fine and the problem was elsewhere.
- **Query your own records.** The "Windows 10 doesn't monitor" bug was cracked by reading the
  **audit log** (devices re-enrolling) and the **device table** (IP recorded, but heartbeat
  "never"). That told us precisely where it broke: after enrolment, before the first authenticated
  call.
- **Check identity and permissions directly.** We asked Windows for the **owner** of the running
  agent process and the **ACL** of the credential file. The answer — runs as an ordinary user,
  file readable only by admins — *was* the diagnosis.
- **Narrow with one decisive fact.** "The exe enrolled" means the exe ran, which means nothing
  blocked it, which rules out every antivirus/SmartScreen theory at once. Look for the one fact
  that eliminates whole families of causes.
- **Reproduce, then fix.** We confirmed the single-file build worked by running the exe alone in
  an empty folder before shipping it, instead of trusting that the flags "should" work.

---

## 6. The ideas that show up again and again

If you remember nothing else, remember these:

- **Idempotency.** Anything that can be retried will be, so make doing it twice safe
  (`get_or_create`, content-addressed storage, "accept a repeat of the same value").
- **Fail visibly, explain the gap.** Silence is the worst output of a monitoring tool — a blank
  spot reads as either "nothing happened" or "the tool broke", and those are opposite. A moment
  with no screenshot is drawn as a labelled frame, not left blank (constitution P3).
- **Order operations for the crash.** Log the access before serving the bytes; write the image
  file before the database row; spool to disk before the network call. Always ask "if this dies
  halfway, what's left?"
- **Deny by default, trust narrowly.** Public is opt-in; proxy headers are trusted only as far as
  configured; authentication is attached only where it's needed.
- **Security choices are trades, and trades get written down.** Every relaxation here — open
  enrolment, plain http on a LAN, the credential ACL, no code signing — is a recorded decision
  with its cost, not a silent shortcut.
- **"Works on my machine" is a permissions question.** When something works for you and not for
  others, compare accounts, tokens, files, and privileges before anything else.

---

## Where to read next, in order

1. `specs/constitution.md` — the rules and, just as useful, the amendment log of what changed and
   why.
2. `server/apps/devices/auth.py` and `permissions.py` — small, sharp, heavily commented.
3. `server/apps/captures/services.py` — the idempotent `store_capture`.
4. `client/Oversee.Agent/EntryPoint.cs` and `Keeper/SessionAgent.cs` — the one-exe-three-jobs
   trick and the session-launch dance.
5. `client/Oversee.Core/Security/ProtectedFile.cs` — DPAPI, ACLs, and the comments around the
   bug in section 3.6.

The comments in this codebase are written to be read. When a file explains *why* it does
something, that paragraph is usually the most valuable thing in it.
