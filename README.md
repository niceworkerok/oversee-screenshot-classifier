# Oversee

A workforce screen-monitoring platform: a **.NET 10 Windows desktop agent** that captures
screenshots from company-owned workstations, and a **Django backend** that ingests them and gives
supervisors an audited review surface.

The monitored person can see that it is running — the agent shows a tray indicator and stops
rather than run without one — and every supervisor view of a screenshot is itself logged. It
used to go further, with a notice they had to accept and a pause they controlled; both were
removed on 2026-10-11. `specs/constitution.md` holds the rules and, in its amendment log, every
one that has been narrowed and what that cost.

> **Status: both halves work end to end.** A workstation enrols from a configuration file with
> nothing typed at it, starts capturing immediately, and its screenshots arrive on the
> server. A supervisor signs in and gets the machines, one machine's day with its screenshots,
> a live wall of what is on each screen now, and a summary of the day by rules an administrator
> writes. One step is left — retention and a setup guide — and it is F4 in
> [`plan.md`](./specs/plan.md), which is also where every deliberate departure from the
> specifications below is recorded.

---

## Running it

You need [uv](https://docs.astral.sh/uv/) on `PATH` and the .NET 10 SDK. Everything runs on one
machine; the server listens on loopback.

**The server**, once:

```
cd server
uv sync
uv run python manage.py migrate
uv run python manage.py setup --username admin --password admin
```

`setup` creates the organisation, the capture policy, your login and a starting set of
categorisation rules. Run it once per database; running it again is harmless but does nothing
new.

There is no enrolment key. Any machine that can reach this server can join it, which is what
makes the agent a folder you copy — and which is the control to put back before the server is
reachable from anywhere but loopback or a network you trust. `specs/plan.md` §2.6 records the
trade.

Then, in a terminal you leave open:

```
cd server
uv run python manage.py runserver 127.0.0.1:8000
```

**The agent.** It needs one line of configuration, the server's address, in
`client/Oversee.Agent/oversee.config.json` — copy `oversee.config.example.json` beside it if the
file is not there:

```json
{ "serverBaseUrl": "http://127.0.0.1:8000" }
```

```
cd client
dotnet build -c Release
.\Oversee.Agent\bin\Release\net10.0-windows\Oversee.Agent.exe
```

One exe, three jobs. Run with no argument and it installs itself: it asks Windows for permission
once (a UAC prompt), copies itself into `Program Files\Oversee`, and registers a LocalSystem
service called "Oversee Agent". Run with `agent` and it is the tray agent that captures — this is
how the service launches it into the person's session. Started by the Service Control Manager it
is the keeper, which relaunches the agent within a second whenever it is closed, so a developer
ending it in Task Manager cannot stop the monitoring; only a local administrator can, because
nothing on Windows is beyond an administrator. `Oversee.Agent.exe uninstall` removes it, elevating
the same way. The keeper writes `C:\ProgramData\Oversee\Service\service.log`.

The agent joins the server on its own and starts capturing straight away. On first run it offers
one window asking who is using the computer, which can be dismissed and reopened later from
"Register username…" in its tray menu; the name shows beside the machine on the review pages and
is a claim, not an account. That window and the tray icon are the only interface it has.

There is no monitoring notice and no acknowledgement. That was removed on 2026-10-11 and it
narrowed what this product promises: a person can see from the tray icon *that* they are being
watched, but the agent no longer tells them what is captured, how often, how long it is kept or
who can see it, and never asks them. `constitution.md` P1 is amended accordingly, and that
amendment is the one entry in the log without the legal review the constitution requires for a
P1 change — get it before running this on anybody else's machine.

**Giving developers the agent.** They do not get a copy by hand; they download it from the
server. Build a self-contained single file with your server address baked in, and publish it:

```
dotnet publish client\Oversee.Agent\Oversee.Agent.csproj -c Release `
  -p:OverseeServerUrl=http://192.168.1.50:8000 `
  --artifacts-path build\agent -o build\agent\out
cd server
uv run python manage.py publish_agent --file ..\build\agent\out\Oversee.Agent.exe --release-version 1.0.0
```

`OverseeServerUrl` is the address developers' agents connect to — your public `https` URL, or
your office LAN address. It is compiled into the exe, so the download is one file with the server
already inside it and nothing a developer can edit to point their screen elsewhere. The
single-file, self-contained settings live in the csproj, so the plain command above is enough.
`--artifacts-path` keeps the build away from `client\Oversee.Agent\bin`, so publishing works
while an agent is running from there. The result is about 170 MB because it carries its own .NET
runtime; nobody has to install one — agent, keeper service and installer in one file.

Then send the developer <http://127.0.0.1:8000/download/>, which needs no sign-in. They download
one `.exe` and run it; there is no zip to unpack and no config file, because the address is
already inside the build.

**What to open**, signed in as the account `setup` made:

| Page | What it is |
|---|---|
| <http://127.0.0.1:8000/> | The machines, and when each last checked in |
| <http://127.0.0.1:8000/review/wall/> | What is on every screen now, refreshed every 15 seconds |
| `/review/device/<id>/` | One machine's day: screenshots, the timeline, the summary |
| <http://127.0.0.1:8000/admin/activity/category/> | The categorisation rules. Edit these; the summary follows |

Two things worth knowing. A screenshot can only be reached through a page that records the view
first, so there is no second way to the image files. And if a sign-in returns `429`, repeated
attempts have locked the address out — `uv run python manage.py axes_reset` clears it.

`uv run python manage.py watch_captures` prints captures as they arrive, which is the quickest
way to tell a silent agent from a silent server.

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

1. **A lawful basis and jurisdiction-appropriate notice.** As of 2026-10-11 the agent no longer
   shows one and no longer records an acknowledgement, so telling people — and getting their
   agreement where the law requires it — is now entirely outside this software.
2. **Deciding who gets `supervisor` scope**, and accepting that their views are audited too.
3. **Deciding whether open enrolment is acceptable on your network.** Any machine that can reach
   the server can join it; there is no key.

This is not production-ready and is not represented as such: at-rest encryption of screenshot
blobs and signed audit entries are known, documented gaps
([`design.md` §8](./specs/design.md#8-security-design)).
