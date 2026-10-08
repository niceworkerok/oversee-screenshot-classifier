# Contributing to Oversee

This is a **spec-driven** project. The specs in [`specs/`](./specs/) are the source of truth;
code follows them, not the other way round. Read
[`specs/constitution.md`](./specs/constitution.md) before proposing anything — it contains hard
limits on what this product may do, and they are not subject to a deadline.

---

## The working loop

```
amend spec.md  →  amend design.md  →  add/update tasks.md  →  implement  →  test
```

The order is not a suggestion
([constitution P8](./specs/constitution.md#p8--the-spec-changes-before-the-code-does)):

- A change to observable behaviour starts in [`spec.md`](./specs/spec.md) as a numbered
  requirement with a priority, not in a branch.
- A requirement with no task, or a task with no requirement (outside explicit infrastructure), is
  a planning bug. The [traceability matrix](./specs/tasks.md#traceability-matrix) is what catches
  it.
- Scope that arrives mid-implementation becomes a new requirement, or it does not get built.
  "While we're here" is not a priority.

If implementation reveals that a spec is wrong, **stop and amend the spec first**, as its own
`docs` commit. Do not leave code and spec disagreeing.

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
| `area` | `repo` · `server` · `agent` · `web` · `ci` · `docs` |

Branch off `main`. One commit per branch — squash if the work needed fixups.

### Commit message format

```
<type>(<scope>): <imperative subject, ≤ 72 chars>

<body: what changed and why. The non-obvious decisions and the trade-offs
you accepted — not a list of files, which git already knows.>

Implements: FR-U2, FR-S3
Tasks: T-212, T-214
Step: S28

Co-Authored-By: <agent, if one did the work>
```

- `Implements:` carries [`spec.md`](./specs/spec.md) requirement IDs. Required on every
  behaviour-changing commit; omitted for pure infrastructure.
- `Tasks:` carries [`tasks.md`](./specs/tasks.md) task IDs.
- Subject in the imperative mood: "add device enrollment endpoint", not "added" or "adds".

---

## Definition of Done

A step is done when **all** of these hold:

- [ ] Tests covering the change are in the **same commit** as the code. A step is not done
      without them.
- [ ] `ruff check`, `mypy`, and `pytest` pass (server); `dotnet format --verify-no-changes`,
      `dotnet build`, and `dotnet test` pass (client).
- [ ] New endpoints appear in the OpenAPI schema, and `openapi/schema.json` is regenerated.
- [ ] New configuration is documented in `.env.example`.
- [ ] Anything a supervisor or a monitored user can see has a line in the runbook or a guide.
- [ ] The commit message carries its requirement and task IDs.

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
server/     Django 5.1 + DRF — apps: org, accounts, devices, ingest, captures, review, audit, retention
web/        React 19 + TS + Vite — supervisor review SPA
client/     .NET 8 — Oversee.Agent (WPF tray), Oversee.Core (pipeline), Oversee.Api (generated), Oversee.Setup (WiX)
specs/      constitution, spec, design, tasks — the source of truth
docs/       runbook, admin guide, supervisor guide, load + acceptance reports
.agents/    hash-pinned agent skills, shared via skills-lock.json
```

Where code goes is a design decision, not a preference — see
[`specs/design.md` §5.1](./specs/design.md#51-project-layout). Two layout rules are enforced by
tests rather than review:

- `apps/<app>/services.py` is the only writer of that app's domain data. Views validate and
  delegate; they do not write.
- `Oversee.Core` never references WPF, so the whole agent pipeline runs headless in CI.

---

## Local setup

```bash
# Server
cd server && uv sync && uv run pytest

# Client
cd client && dotnet build && dotnet test

# Web
cd web && npm install && npm run dev

# Full stack
docker compose up
```

### Agent skills

`.agents/skills/` and `skills-lock.json` are committed — a shared, hash-pinned skill set. The
per-tool adapter directories (`.claude/`, `.cursor/`) are **machine-local**: they hold absolute
symlinks that break in a clone at a different path, and they are gitignored. Recreate them after
cloning:

```bash
npx skills@latest add mattpocock/skills --skill improve-codebase-architecture
```

Adding a skill is its own `chore(skills)` commit, with the lockfile change included.
