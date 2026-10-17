# Tasks: Screenshot Classification on AWS (S3 + Lambda)

Related: [spec.md](spec.md) · [design.md](design.md)

Each task lists what it covers (spec IDs) and when it is **done**. Do them in order inside each
phase. Tasks marked (P) can run in parallel with the task before them. Task IDs start with `A-`
so they do not mix with the classifier's `T-` tasks.

## Phase 0 — Decisions and docs

- [x] **A-01 Mark the old worker loop as replaced.** In the classifier docs, mark design §5
  (database worker loop), spec §10 decision 3, and tasks T-15 and T-16 as replaced by this
  pipeline, with a link here. Move the README's Django guide to "replaced" as well.
  Done: no doc still tells anyone to build `classify_worker`.
- [ ] **A-02 Confirm the decisions in spec §10.** Who writes to S3, how results reach Django
  (decided 2026-10-13: a results queue; changed 2026-10-17: the queue plus a Pipe that posts to
  Django), where the result is stored, and the region. Write the answers into spec §10.
  Done: each decision says "Decided" with the answer. Needs the main project's owner.
- [x] **A-03 AWS account setup.** (P) A dev AWS account (or section of one) and a budget alarm,
  set up in the Console ([console-setup.md](console-setup.md) §1). No tools are installed on
  the developer machine.
  Done: the budget exists with its alert email address.

## Phase 1 — The handler code (no AWS needed)

- [x] **A-04 Package skeleton.** `server/ai/aws/` with `handler.py`, `events.py`, `callback.py`,
  and `tests/aws/`. CI runs the new tests.
  Done: an empty handler test passes in CI.
- [x] **A-05 Event parsing and filtering.** Turn an SQS event into S3 records; decode
  URL-encoded keys; skip keys outside the originals prefix and without an image suffix.
  Done: tests for one record, several records, a key with spaces and `+`, a thumbnail key, a
  `.txt` key, and an SQS message that is not an S3 event (for example the S3 test event).
  Covers FR-A1, FR-A7.
- [x] **A-06 Reading from S3.** Read the object into memory with a 50 MB limit checked before
  download (from the object size), never writing to `/tmp`.
  Done: tests with a fake S3 for a normal object, a too-large object, and a missing object.
  Covers FR-A2, FR-A4, NFR-A4.
- [ ] ~~**A-07 Callback client.**~~ **Replaced** by A-19 (results queue), because Django is in a
  private network that AWS cannot reach. Old scope, kept as a record: `POST` with the bearer token from Secrets Manager (read once per
  copy), 10 s timeout, and the status rules in design §4.
  Done: tests with a fake HTTP server for `2xx`, `4xx`, `429`, `5xx`, timeout, and the header.
  Covers FR-A3.
- [x] **A-08 Handler and error routing.** Bad image → `failed` callback, no retry; any other
  error → `batchItemFailures`; logs without keys or tokens.
  Done: tests with `FakeBackend` for each path, plus a test that no log line contains the key
  or the token. Covers FR-A4, FR-A5, FR-A6, NFR-A5. (A-19 switches its callbacks to results.)

## Phase 2 — The container image

- [ ] **A-09 Dockerfile and CodeBuild build.** Lambda Python 3.12 base image, CPU-only torch,
  the package, the pinned model baked into `/opt/hf`, `HF_HUB_OFFLINE=1` (Dockerfile written
  in `2fd18ee`). `aws/buildspec.yml` builds it in CodeBuild and pushes it to ECR;
  [console-setup.md](console-setup.md) §2–3 creates the repository and the project.
  Done: a CodeBuild build passes, the image is in ECR, and the image size from the build log is
  noted. Covers FR-A9, FR-A11.
  Result (2026-10-13): build 4 passed in about 3 minutes from a zip of commit `ab17874`; image
  `build-4` is 1,920 MB in ECR (compressed). The uncompressed size from the build log is not
  recorded yet, so this stays open until it is. This image still holds the callback code; A-19
  needs a new build.
- [ ] **A-10 Container check.** `aws/container_check.py`, run by the buildspec inside the built
  image with the network off and a read-only filesystem: loads the model at import, classifies
  a drawn image through `process()` with a fake S3, and calls `handler()` with an empty batch.
  Done: the CodeBuild log shows the check passing, and a failing check stops the push.
  Covers FR-A9, NFR-A7.
  Result (2026-10-13): build 4 pushed `build-4`, which the buildspec only does after the check
  passes. Stays open until the `container check passed` line is seen in the log.
- [x] **A-10a Offline end-to-end test without the container.** A slow test runs the handler
  module with the real model and the network blocked: importing it with
  `AWS_LAMBDA_FUNCTION_NAME` set loads the model, as Lambda's init phase does, then `process()`
  handles a saved SQS event with a fake S3 and a recording callback.
  Done: `pytest -m slow` passes; the callback is `done` and its scores equal calling
  `screen_classifier.classify()` directly on the same bytes. Added because A-09 and A-10 need
  Docker, which the development machine does not have. It does not replace A-10: it says
  nothing about the image building, the model being inside it, or Lambda's read-only
  filesystem. Covers NFR-A7, part of FR-A9.

## Phase 2b — Results through a queue

Added 2026-10-13: Django runs in a private network, so the Lambda cannot call it. Results go to
a second SQS queue that Django fetches from (spec §6, design §2.2 and §4). Since 2026-10-17 the
queue stays but a Pipe delivers from it instead of a fetcher (Phase 5).

- [x] **A-19 Results sender.** Replace `aws/callback.py` with `aws/results.py`, which sends the
  spec §6 JSON to `RESULTS_QUEUE_URL` with boto3. Update the handler, the Dockerfile's `COPY`
  line, `container_check.py`, and the A-10a offline test to use it, and remove the token and
  Secrets Manager code.
  Done: tests with a fake SQS client for a `done` result, a `failed` result, and a failed send
  (which ends in `batchItemFailures`); the log test checks that no line contains the key; the
  offline test checks the sent message's scores equal `classify()` on the same bytes.
  Covers FR-A3, FR-A4, FR-A5, FR-A10, NFR-A5.
- [x] **A-20 Console guide for the results queue.** Update [console-setup.md](console-setup.md):
  remove the secret (§5) and the recorder Lambda (§8); add the results queue (14-day retention,
  60 s visibility timeout, 20 s receive wait, SSE), Django's IAM user with its access key and
  receive-and-delete policy, `sqs:SendMessage` in the classifier role, `RESULTS_QUEUE_URL` on
  the Lambda, a second stuck-message alarm, polling the results queue in the first test, and the
  removal steps.
  Done: the guide matches design §4–6, and no section mentions the callback, the token, or the
  recorder. Covers FR-A11, FR-A12, NFR-A6.

## Phase 2c — Delete each screenshot once classified

Added 2026-10-16: the bucket kept every screenshot forever, though the classifier needs each one
only for the minute it takes to classify it (spec FR-A13).

- [x] **A-21 Delete after classifying.** The handler deletes the original after its result is
  sent (`done` or `failed`); a failed delete is a logged warning, not a retry. A missing object
  sends no result. `container_check.py` checks the delete. The guide adds `s3:DeleteObject` to
  the classifier role (§7) and a 7-day lifecycle rule on `assets/` (§4).
  Done: a CodeBuild build with this code passes its container check, the role and the lifecycle
  rule are changed in the Console, and the §12 first test shows a `done` result with the image
  gone from `assets/`. Covers FR-A4, FR-A6, FR-A7, FR-A13, NFR-A6.
  Result (2026-10-17): built from commit `27cdaad` as `build-6`, which the buildspec only pushes
  after the container check passes, and deployed to the Lambda. The role has
  `s3:DeleteObject` and the bucket has `expire-leftover-originals`. The §12 first test gave a
  `done` result and the image was gone from `assets/` afterwards. Reported by the owner; the
  build log and screenshots were not reviewed here. Not yet seen: a repeated event giving no
  second result (AC-A4), which waits for A-13.

- [ ] **A-22 Fingerprint, model, and time in each result.** Every result message carries
  `sha256` (computed from the bytes read, `null` for a too-large object), `model`
  (`<model id>@<revision>`), and `classified_at` (UTC, to the second), and no longer carries
  `top`, which Django works out from `scores` (spec §6). `container_check.py` checks all of it.
  Done: a CodeBuild build with this code passes its container check, and the §12 first test
  shows a result with the three fields and no `top`. Covers FR-A3.

## Phase 3 — Deploy to the dev account

- [x] **A-11 Console setup.** Follow [console-setup.md](console-setup.md) §4–12, except §8
  (Django's user), which waits for A-15, and §11 (alarms), moved to A-13 and A-15: bucket, results queue, input queue (no DLQ) and its
  policy for S3, the classifier role per design §5, classifier Lambda (container image built
  after A-19, 3008 MB, 300 s) and its SQS trigger (batch 1, max concurrency 5, partial
  failures), and bucket notification on the originals prefix.
  Done: each section's check is confirmed from a screenshot, and the S3 test event reaches the
  queue without starting a classification. Covers FR-A8, FR-A10, FR-A11, NFR-A6, NFR-A9.
  Progress (2026-10-13/14): §4–7, §9, §10, and the §12 first test are done and checked from
  screenshots, with `build-5`; a test upload gave a correct `done` result in the results
  queue. §11 (alarms) was deferred on 2026-10-15: while testing, failures are watched in the
  Console by hand, and an alarm on the results queue would fire after every test until Django's
  fetcher exists.
- [ ] **A-12 Measure cold starts.** Time the init phase and the first request after a quiet
  period, from CloudWatch.
  Done: numbers saved in `eval/RESULTS.md`, and a yes/no on whether the 10 s init limit is
  exceeded. Covers NFR-A2.
  Known so far (2026-10-13): yes, it is exceeded, and the first cold starts took over 60 s,
  so NFR-A2 ("may add up to 60 s") is not met yet. The timeout was raised to 300 s to make it
  work (design §3.4). Try SnapStart first, then measure with and without it.
- [ ] **A-13 End-to-end test.** First create the input-queue alarm (guide §11 steps 1–8), so a
  lasting failure is noticed from here on (FR-A5). Results are read by polling the results queue in the Console,
  in place of Django. Upload test images (drawn screens, no real screenshots), including a
  missing-object case, then check AC-A1 to AC-A6. Finally follow the guide's removal section and check AC-A7.
  Done: each AC is checked and the result is written down. Covers AC-A1 to AC-A7.

## Phase 4 — Tune and hand over

- [ ] **A-14 Memory, speed, and cost.** Run the same images at 3008, 4096, 6144, and 10240 MB.
  The dev account allows only 3008 MB today, so the larger sizes need a quota increase from AWS
  Support first.
  Record time per image and cost per 1,000 images, and pick the setting.
  Done: table in `eval/RESULTS.md`; memory setting updated in the guide and the Lambda; design §8 updated
  with measured cost. Covers NFR-A1, NFR-A3, NFR-A8.
- [ ] ~~**A-15 Django fetcher.**~~ **Replaced** on 2026-10-17 by A-23 and A-24: Django is
  deployed with a public HTTPS address, so an EventBridge Pipe pushes results to it instead
  (spec §10 decision 2, design §2.2). Old scope, kept as a record: a long-running process in
  Django that receives from the results queue with its own access key, saves each result, and
  deletes the message only after saving.

## Phase 5 — Results to the deployed Django

Added 2026-10-17. Do A-23 before A-24: the Pipe needs an endpoint to post to.

- [ ] **A-23 Django results endpoint.** (main project) `POST /api/v1/classifier/results` as in
  spec §6.1: checks `X-Oversee-Token` against a setting, reads `{"result": ...}`, saves the
  result on the image matched by `sha256`, and answers within 5 s with `2xx` (saved, or image
  unknown), `401` (bad token), `400` (unusable message), or `5xx` (could not save). Saving the
  same result twice is harmless. Needs the main spec's requirement for storing classification
  results first, which today lists classification of image content as a non-goal.
  Done: verified in the main project against the deployed Django. Covers FR-A12.
- [ ] **A-24 Pipe to Django.** Follow [console-setup.md](console-setup.md) §8: the token, the
  connection `oversee-django`, the API destination `oversee-django-results`, and the Pipe
  `oversee-results-to-django`. Then create the results-queue alarm (guide §11 step 9).
  Done: each §8 check is confirmed from a screenshot, and AC-A8 is checked: a test upload's
  result is saved in Django with the results queue empty afterwards, and with the token changed
  on one side results wait in the queue until it is fixed. Covers FR-A3, FR-A12, NFR-A6, AC-A8.

## Later / only if needed

- [ ] **A-16 Smaller image without the text encoder.** Precompute the category vectors at build
  time and ship only the image half of the model. Only if A-12 shows slow cold starts or A-14
  shows memory problems.
- [ ] **A-17 Try arm64 (Graviton).** Usually cheaper per second. Only if A-14 shows cost matters;
  compare speed and scores first.
- [ ] **A-18 Re-classify old screenshots.** Send existing objects through the queue, for example
  after a prompt change. Needs a new requirement in spec §7 first.
