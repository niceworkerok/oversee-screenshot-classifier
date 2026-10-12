# Tasks: Screenshot Classification on AWS (S3 + Lambda)

Related: [spec.md](spec.md) · [design.md](design.md)

Each task lists what it covers (spec IDs) and when it is **done**. Do them in order inside each
phase. Tasks marked (P) can run in parallel with the task before them. Task IDs start with `A-`
so they do not mix with the classifier's `T-` tasks.

## Phase 0 — Decisions and docs

- [ ] **A-01 Mark the old worker loop as replaced.** In the classifier docs, mark design §5
  (database worker loop), spec §10 decision 3, and tasks T-15 and T-16 as replaced by this
  pipeline, with a link here. Move the README's Django guide to "replaced" as well.
  Done: no doc still tells anyone to build `classify_worker`.
- [ ] **A-02 Confirm the decisions in spec §10.** Who writes to S3, the callback, where the
  result is stored, and the region. Write the answers into spec §10.
  Done: each decision says "Decided" with the answer. Needs the main project's owner.
- [ ] **A-03 AWS account setup.** (P) A dev AWS account (or section of one), the AWS CLI, SAM
  CLI, and Docker on the developer machine, and a budget alarm on the account.
  Done: `sam --version` and `docker info` work; the budget alarm exists.

## Phase 1 — The handler code (no AWS needed)

- [ ] **A-04 Package skeleton.** `server/ai/aws/` with `handler.py`, `events.py`, `callback.py`,
  and `tests/aws/`. CI runs the new tests.
  Done: an empty handler test passes in CI.
- [ ] **A-05 Event parsing and filtering.** Turn an SQS event into S3 records; decode
  URL-encoded keys; skip keys outside the originals prefix and without an image suffix.
  Done: tests for one record, several records, a key with spaces and `+`, a thumbnail key, a
  `.txt` key, and an SQS message that is not an S3 event (for example the S3 test event).
  Covers FR-A1, FR-A7.
- [ ] **A-06 Reading from S3.** Read the object into memory with a 50 MB limit checked before
  download (from the object size), never writing to `/tmp`.
  Done: tests with a fake S3 for a normal object, a too-large object, and a missing object.
  Covers FR-A2, FR-A4, NFR-A4.
- [ ] **A-07 Callback client.** `POST` with the bearer token from Secrets Manager (read once per
  copy), 10 s timeout, and the status rules in design §4.
  Done: tests with a fake HTTP server for `2xx`, `4xx`, `429`, `5xx`, timeout, and the header.
  Covers FR-A3.
- [ ] **A-08 Handler and error routing.** Bad image → `failed` callback, no retry; any other
  error → `batchItemFailures`; logs without keys or tokens.
  Done: tests with `FakeBackend` for each path, plus a test that no log line contains the key
  or the token. Covers FR-A4, FR-A5, FR-A6, NFR-A5.

## Phase 2 — The container image

- [ ] **A-09 Dockerfile.** Lambda Python 3.12 base image, CPU-only torch, the package, the
  pinned model baked into `/opt/hf`, `HF_HUB_OFFLINE=1`.
  Done: `docker build` works; the image size is noted. Covers FR-A9.
- [ ] **A-10 Local container test.** Run the image with the Runtime Interface Emulator and send
  a saved SQS event that points to a local test file (or a fake S3).
  Done: the handler returns a correct result inside the container with the network turned off.
  Covers FR-A9, NFR-A7.
- [ ] **A-10a Offline end-to-end test without the container.** A slow test runs the handler
  module with the real model and the network blocked: importing it with
  `AWS_LAMBDA_FUNCTION_NAME` set loads the model, as Lambda's init phase does, then `process()`
  handles a saved SQS event with a fake S3 and a recording callback.
  Done: `pytest -m slow` passes; the callback is `done` and its scores equal calling
  `screen_classifier.classify()` directly on the same bytes. Added because A-09 and A-10 need
  Docker, which the development machine does not have. It does not replace A-10: it says
  nothing about the image building, the model being inside it, or Lambda's read-only
  filesystem. Covers NFR-A7, part of FR-A9.

## Phase 3 — Deploy to the dev account

- [ ] **A-11 SAM template.** Queue (no DLQ), queue policy for S3, bucket notification with
  prefix and suffix filters, Lambda (container image, 4096 MB, 60 s), event source mapping
  (batch 1, max concurrency 5, partial failures), secret, IAM role per design §5, alarm on the
  age of the oldest message.
  Done: `sam validate` passes; `sam deploy --config-env dev` creates the stack; deleting the
  stack removes it and keeps the bucket. Covers FR-A8, FR-A10, FR-A11, NFR-A6, NFR-A9, AC-A7.
- [ ] **A-12 Measure cold starts.** Time the init phase and the first request after a quiet
  period, from CloudWatch.
  Done: numbers saved in `eval/RESULTS.md`, and a yes/no on whether the 10 s init limit is
  exceeded. Covers NFR-A2.
- [ ] **A-13 End-to-end test.** A small test endpoint that records callbacks. Upload test images
  (drawn screens, no real screenshots), then check AC-A1 to AC-A6.
  Done: each AC is checked and the result is written down. Covers AC-A1 to AC-A6.

## Phase 4 — Tune and hand over

- [ ] **A-14 Memory, speed, and cost.** Run the same images at 3008, 4096, 6144, and 10240 MB.
  Record time per image and cost per 1,000 images, and pick the setting.
  Done: table in `eval/RESULTS.md`; memory setting updated in the template; design §8 updated
  with measured cost. Covers NFR-A1, NFR-A3, NFR-A8.
- [ ] **A-15 Django endpoint.** (main project) `/internal/classifications` checks the token,
  matches the image by bucket + key, and saves the result as an update. Its schema is in the
  main OpenAPI file.
  Done: tested in the main project; AC-A1 passes against the real endpoint instead of the test
  endpoint. Needs A-02 first.

## Later / only if needed

- [ ] **A-16 Smaller image without the text encoder.** Precompute the category vectors at build
  time and ship only the image half of the model. Only if A-12 shows slow cold starts or A-14
  shows memory problems.
- [ ] **A-17 Try arm64 (Graviton).** Usually cheaper per second. Only if A-14 shows cost matters;
  compare speed and scores first.
- [ ] **A-18 Re-classify old screenshots.** Send existing objects through the queue, for example
  after a prompt change. Needs a new requirement in spec §7 first.
