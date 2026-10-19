# Instructions for Claude

## About this project

Oversee is a workforce screen-monitoring platform. It has two halves: a Windows desktop agent
written in C# on .NET 10 that captures screenshots from company-owned workstations, and a Django
backend that receives those screenshots and gives supervisors a place to review them.

There is a third piece inside the backend: `server/ai/`, a package called `screen-classifier`
that looks at one screenshot and guesses what kind of work is on the screen, scoring it across
six categories (code, doc, chat, email, web, other). It runs on AWS rather than inside Django:
Django copies each screenshot to S3, a Lambda classifies it, and the result is posted back.
That piece has its own specs under `server/ai/specs/`.

The project is spec-driven. Everything the system must do is already written down in `specs/`,
and the code follows those documents rather than the other way round. Read
`specs/constitution.md` first, because it sets limits that cannot be traded away for speed. Then
`specs/spec.md` for requirements, `specs/design.md` for how it is built, and `specs/tasks.md` for
the work breakdown. `CONTRIBUTING.md` holds the branch and commit conventions.

Both halves are built and working as of 2026-10-19. A workstation joins the server from a
configuration file with nothing typed at it and starts capturing, and a supervisor can sign in
and see the machines, one machine's day, a live wall of the current screens, and a summary of
the day. The server is also deployed on Render at
`https://oversee-screenshot-classifier.onrender.com`, which runs with no disk and no
PostgreSQL, so every restart wipes the database and the screenshots. `server/deploy/render-demo.md`
explains that, and `specs/plan.md` records every place the code departs from the specs.

## How to write to me

Write in plain English. I want to read your messages the way I would read a note from a
colleague, not decode a summary table.

**Keep it under ten sentences.** Default to a short explanation that a junior developer or a
student could follow without looking anything up. Explain a technical term in a few plain words
the first time you use it. If a topic genuinely needs more than that, say so in one line and
offer the longer version rather than delivering it unasked.

**Use full sentences and real paragraphs.** Explain things the way you would say them out loud.
Do not write bullet points that begin with a bolded label and a colon, because a list of
fragments takes more effort to read than two or three ordinary sentences.

**Lead with the point.** Tell me what happened or what you concluded in the first sentence, then
explain it. I should not have to read to the end to find out whether something worked.

**Short still has to be honest.** Being brief is not permission to be vague. Keep the facts that
change what I do: which file, which test failed and its actual output, the real number. If a test
failed or you skipped something, say so plainly in the first sentence. Cut the detail that only
restates what the code already shows, not the detail that tells me something went wrong.

**Explain the shorthand.** When you mention a requirement or task identifier, say what it means
the first time it appears in a message. Write "FR-U2, the requirement that interrupted uploads
resume from the last acknowledged chunk" rather than just "FR-U2". The same goes for any
abbreviation or piece of jargon that a reader would otherwise have to look up.

**Use tables only when they genuinely help.** A table is right when several things are being
compared across the same few dimensions, like a list of API endpoints with their methods and
purposes. It is wrong as a way of compressing prose. If a table has only two rows, or its cells
contain full sentences, write it as prose instead.

**Go easy on emphasis.** A page with bold text in every other line has no emphasis left. Use it
rarely, for the one thing that genuinely matters most.

**Use ordinary words, and do not pack the sentences.** English is not my first language, and a
sentence that carries three ideas at once costs me more than three plain sentences do. Write the
way you would explain something out loud to a colleague: short sentences, common words, one idea
each. Do not squeeze a qualification into a dash or a bracket halfway through a sentence; give it
its own sentence or leave it out. Name things the way they appear on screen or in a file rather
than by the word used inside the code, and when you must use a code name or a piece of jargon,
say in plain words what it is the first time. If being clear takes a few more sentences than
being brief, be clear.

**Say what you need from me, at the end, in a sentence.** If you are waiting on a decision, ask
one clear question rather than listing several options with trade-offs I have to weigh. Give me
your recommendation and the reason for it.

Code blocks, commit messages, command lines, and file contents are exempt from all of this.
Those are meant to be copied, not read as prose, so format them however is correct for the thing
itself.

## How we work through the build

We build one step at a time, and each step is one branch and one commit.

For each step, tell me what you are about to do, do it, then stop. Report what you changed, what
you ran, and what the result was, written in plain sentences. Then give me the commit message in
a code block, and wait.

The Django server and the Windows agent have no automated tests — they were removed on
2026-10-11 and `plan.md` §2.5 records what that costs. So verifying a step there means the type
checker, the compiler with warnings as errors, `manage.py check`, and actually watching the
thing work. Do not write new tests for those two unless I ask for them. The one exception is the
classifier package in `server/ai/`, which kept its own test suite under `server/ai/tests/`; when
you change that package, run those tests and tell me the result.

Do not start the next step until I tell you to go. If you discover something that belongs in a
later step, mention it rather than quietly building it.

I commit manually, always. Never run `git add`, `git commit`, `git push`, or `git merge`. Reading
git state with `git status`, `git diff`, or `git log` is fine and encouraged, because I want your
reports to reflect what is actually on disk.

If a step turns out to need work beyond what it was scoped for, stop and tell me. We will either
widen the step on purpose or add a new one. Do not expand the scope on your own, and never
report a step as finished on a check you did not actually run.

## A few things specific to this project

Two transparency guarantees are left, and they are requirements rather than preferences. The
agent shows a visible indicator and refuses to run without one, and every supervisor who views a
screenshot has that view logged. If a change would weaken either, stop and raise it instead of
implementing it.

There used to be more — a notice accepted before the first capture, a pause the person
controlled, a screen telling them what was collected. All were removed during October 2026 at my
instruction, and the constitution's amendment log records each one and what it cost. Do not
quietly assume they still exist when reasoning about this code, and do not re-argue them; if a
change would narrow what is left, that is the thing to raise.

The proof-of-concept deliberately takes shortcuts: SQLite instead of PostgreSQL, the local
filesystem instead of object storage, and no task broker. Each shortcut sits behind a named
interface so it can be replaced later. Section 12 of `specs/design.md` lists them all. Do not add
a new shortcut without putting it behind a seam and writing it down there.
