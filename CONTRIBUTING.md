# Contributing to Oversee

This is a **spec-driven** project. The specs in [`specs/`](./specs/) are the source of truth;
code follows them, not the other way round. Read
[`specs/constitution.md`](./specs/constitution.md) before proposing anything — it contains hard
limits on what this product may do, and they are not subject to a deadline.

---

## The working loop

```
decide in plan.md  →  implement with its tests  →  verify  →  one commit
```

The order is not a suggestion
([constitution P8](./specs/constitution.md#p8--the-spec-changes-before-the-code-does)):

- A change to observable behaviour is written down before it is built. In practice that means a
  step in [`plan.md`](./specs/plan.md), which is where the V1 scope and every amendment to the
  older specifications live.
- Scope that arrives mid-implementation becomes its own step, or it does not get built. "While
  we're here" is not a priority.
- Verifying a step often shows something the step did not expect. That goes in the ledger too,
  including when it contradicts what the step said it would do. A plan that only records
  intentions is a plan nobody can trust afterwards.

If implementation reveals that a specification is wrong, **stop and record the amendment first**,
in `plan.md` §2. Do not leave code and documents quietly disagreeing.

---

## One step, one branch, one commit

Work proceeds as a sequence of small, independently reviewable steps. Each step is scoped so its
diff can be read in one sitting and reverted without untangling anything else.

For each step:

1. State the step and what it will touch.
2. Implement it — code **plus its tests**, nothing outside the step's scope.
3. Report: files changed, tests run and their result, anything discovered that belongs in a later
   step.
4. Open a PR with the commit message below.
5. Review, commit, merge, delete the branch.

A step that turns out to need work outside its scope is not quietly widened. Stop, say so, and
either widen it deliberately or add a new step.

### Branch naming

```
<type>/<area>-<slug>          e.g. feat/server-device-jwt
```

| | |
|---|---|
| `type` | `feat` · `fix` · `chore` · `test` · `docs` · `ci` · `refactor` |
| `area` | `repo` · `server` · `agent` · `docs` |

Branch off `main`. One commit per branch — squash if the work needed fixups.

### Commit message format

```
<type>(<scope>): <imperative subject, ≤ 72 chars>

<body: what changed and why. The non-obvious decisions and the trade-offs
you accepted — not a list of files, which git already knows.>

Co-Authored-By: <agent, if one did the work>
```

- No trailer of requirement and task identifiers. They were dropped once the step ledger in
  [`plan.md`](./specs/plan.md) became the record: it already names what a step set out to do,
  what verifying it actually showed, and where those two differed. Two places to look is one
  too many.
- Subject in the imperative mood: "add device enrollment endpoint", not "added" or "adds".

---

## Definition of Done

A step is done when **all** of these hold:

- [ ] `ruff check`, `mypy`, `manage.py check` and `manage.py makemigrations --check` pass
      (server); `dotnet format --verify-no-changes` and `dotnet build` pass with warnings as
      errors (client).
- [ ] The change was watched working — a real agent against a real server, not only read. There
      are no automated tests in this project as of 2026-10-11 (`plan.md` §2.5), so this is the
      only thing standing between a change and a wrong statement about somebody's working day.
- [ ] A change to a request or a reply is matched on both sides by hand. There is no schema and
      no test asserting the bytes; nothing catches drift for you, and the last two times it
      drifted the first sign was a 400 on a real enrolment.
- [ ] New configuration is documented in `.env.example`.
- [ ] Anything a supervisor or a monitored user can see is written down somewhere they will find it.
- [ ] The step has a row in the `plan.md` ledger saying what verifying it actually showed.

### Things that are never acceptable

| Don't | Why |
|---|---|
| Comment out, skip, or weaken a failing test to go green | The test is the requirement. Fix the code or amend the spec. |
| Defer a security regression test to "the hardening phase" | A suite written after the fact tests what was built, not what was required ([constitution P7](./specs/constitution.md#p7--tests-are-the-acceptance-criteria)). |
| Serve screenshot bytes without writing an `AccessLog` row first | [Constitution P2](./specs/constitution.md#p2--watching-the-watchers). This is the one invariant most easily broken by a convenience refactor. |
| Add a capture capability not named by a requirement | [Constitution P1 and P4](./specs/constitution.md#p1--transparency-is-a-product-invariant-not-a-feature). Collection is bounded by the spec. |
| Introduce a POC shortcut without a named seam | [Constitution P9](./specs/constitution.md#p9--poc-shortcuts-live-behind-named-seams). An undocumented shortcut is debt nobody agreed to. |
| Log a token, credential, secret, or image path | [`spec.md` NFR-8](./specs/spec.md#6-non-functional-requirements). |

---

## Repository layout

```
server/     Django 5.2 + DRF — apps: org, accounts, devices, captures, activity, audit, common
client/     .NET 10 — Oversee.Agent (WPF tray), Oversee.Core (capture, spool, upload)
specs/      constitution, spec, design, tasks, plan — the source of truth
.agents/    hash-pinned agent skills, shared via skills-lock.json
```

Where code goes is a design decision, not a preference — see
[`specs/design.md` §5.1](./specs/design.md#51-project-layout). Two layout rules are enforced by
tests rather than review:

- `apps/<app>/services.py` is the only writer of that app's domain data. Views validate and
  delegate; they do not write.
- `Oversee.Core` never references WPF, so the whole agent pipeline runs headless, with no
  desktop session and a fake screen.

---

## Local setup

```bash
# Server
cd server && uv sync && uv run ruff check . && uv run mypy

# Client
cd client && dotnet build -c Release && dotnet format --verify-no-changes
```

To actually run it, rather than test it:

```bash
cd server
uv run python manage.py setup --username admin --password admin   # once per database
uv run python manage.py runserver 127.0.0.1:8000                  # one terminal
uv run python manage.py watch_captures                            # prints captures as they arrive
```

Put the server's address in `oversee.config.json` beside the agent's executable, then start
`client/Oversee.Agent/bin/Release/net10.0-windows/Oversee.Agent.exe`. There is no enrolment key:
any machine that can reach the server joins it. The agent offers a name window, which can be
dismissed, and then shows the notice — nothing is captured until that is accepted. The full
walkthrough is in [`README.md`](./README.md#running-it).

### Agent skills

`.agents/skills/` and `skills-lock.json` are committed — a shared, hash-pinned skill set. The
per-tool adapter directories (`.claude/`, `.cursor/`) are **machine-local**: they hold absolute
symlinks that break in a clone at a different path, and they are gitignored. Recreate them after
cloning:

```bash
npx skills@latest add mattpocock/skills --skill improve-codebase-architecture
```

Adding a skill is its own `chore(skills)` commit, with the lockfile change included.
