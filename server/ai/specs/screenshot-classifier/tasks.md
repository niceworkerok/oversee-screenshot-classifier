# Tasks: Screenshot Content Classifier

Related: [spec.md](spec.md) · [design.md](design.md)

Each task lists what it covers (spec IDs) and when it is **done**.
Do them in order inside each phase. Tasks marked (P) can run in parallel with the task before them.

## Phase 0 — Decisions

- [x] **T-01 Confirm categories.** Review spec §4 and answer the open questions in spec §10.
  Done: the category list and the worker-vs-request choice are written into spec.md (spec §10).
- [ ] **T-02 Collect eval screenshots.** (P) Take about 25 screenshots per category (at least 20) on team work machines, using test email and chat accounts, as decided in spec §10 question 2. Save each one in `eval/data/<category>/`; a second person checks the folders. Keep the set out of git. `eval/collect.py` (added 2026-10-19) saves each display every 30 s into `eval/inbox/` while you work, for sorting into those folders by hand.  Done: folder is filled; a count per category is noted in `eval/README.md`. Covers AC-1.

## Phase 1 — Project skeleton

- [x] **T-03 Project setup.** `pyproject.toml` (Python ≥ 3.10; deps: `torch` CPU, `transformers`, `pillow`, `numpy`, `pyyaml`; dev: `pytest`, `ruff`, `scikit-learn`), package folder, `README.md` stub.
  Done: `pip install -e .[dev]` works; `pytest` runs (one import smoke test, because pytest exits with an error when it finds no tests).
- [x] **T-03a CI.** (added after T-03) `.github/workflows/ai.yml` runs `ruff check`, `ruff format --check`, `mypy` and `pytest` in `server/ai` on Python 3.10 and 3.12, with CPU-only torch. The server workflow does not cover this package.
  Done: the workflow runs on a pull request and passes.
- [x] **T-04 Errors + config.** `errors.py`, `config.py`, `default_config.yaml` with the prompts in design §2.1. Includes validation rules from design §4.1.
  Done: unit tests for valid config, missing `other`, empty prompts, bad temperature. Covers FR-4, FR-5.
- [x] **T-05 Image loading.** `image_io.load_image` per design §4.2.
  Done: tests for path, bytes, `BytesIO`, PIL input, RGBA→RGB, broken bytes, empty bytes, and oversized image. Covers FR-6, NFR-6.

## Phase 2 — v1 zero-shot

- [x] **T-06 Backend interface.** `backends/base.py` plus a `FakeBackend` for tests.
  Done: the protocol is defined; the fake returns fixed probabilities. Covers FR-9.
- [x] **T-07 SigLIP zero-shot backend.** `backends/siglip_zero_shot.py` per design §4.4 (prompt ensemble, cached category vectors, NaFlex `max_num_patches`, temperature softmax).
  Done: a slow test on 2–3 sample images gives rows that sum to 1, with the expected top category. Covers FR-1, FR-5.
  The sample images are drawn by the test itself with Pillow (for example, monospaced code text on a dark
  background for `code`, and a plain single-color screen for `other`). No real screenshot is committed to git,
  and the eval set is not used, because it stays out of git (spec §10 question 2, NFR-6).
- [x] **T-08 ScreenClassifier.** Lazy load with a lock, inference lock, `classify`, `classify_batch`, `warmup`, result formatting with an exact sum of 1.0.
  Done: tests with `FakeBackend` check the JSON shape, rounding, the sum, `top`, and a 10-thread concurrent call. Covers FR-1, FR-2, FR-3, FR-7, AC-2.
- [x] **T-09 Module API + env config.** `classify / classify_batch / warmup` in `__init__.py`; `SCREEN_CLASSIFIER_CONFIG` env var.
  Done: `from screen_classifier import classify` works in a fresh Python shell.
- [x] **T-10 CLI.** `python -m screen_classifier img.png [--config] [--download]`.
  Done: prints valid JSON; `--download` fills the HF cache. Covers FR-8.
- [x] **T-11 Offline check.** Integration test run with `HF_HUB_OFFLINE=1` after `--download`.
  Done: passes. Covers NFR-4, AC-4.

## Phase 3 — Measure and tune v1

- [x] **T-12 Eval script.** `eval/evaluate.py`: accuracy, per-class report, confusion matrix, log-loss.
  Done: the script runs on `eval/data` and prints a report.
- [x] **T-13 Benchmark script.** (P) `eval/benchmark.py`: p50/p95 latency and peak RSS for `max_num_patches` ∈ {256, 576, 1024}.
  Done: the results table is saved in `eval/RESULTS.md`. Covers NFR-1, NFR-2, AC-3.
- [x] **T-13a Free the text encoder after load.** (added after T-13) The benchmark showed about 2.19 GB, over NFR-2. After `load()` builds the category vectors, the SigLIP backend frees the text encoder (design §4.4).
  Done: a slow test shows the scores still equal the full model's own scoring, and that the text encoder is gone; `eval/RESULTS.md` has the new memory numbers. Covers NFR-2.
- [ ] **T-14 Tune prompts, patches, temperature.** Use T-12 and T-13 to pick the final defaults.
  Done: the defaults are updated, and accuracy and latency are recorded in `eval/RESULTS.md`. Target: AC-1 v1 (≥ 75%).

## Phase 4 — Hand-off to Django

- [ ] ~~**T-15 Worker loop.**~~ **Replaced** by the AWS pipeline ([aws-pipeline/tasks.md](../aws-pipeline/tasks.md)); do not build.
  Old scope, kept as a record: In the Django app, per design §5: the `Screenshot` fields (§5.1), `ClassificationQueue` and `DatabaseClassificationQueue` with `SELECT ... FOR UPDATE SKIP LOCKED` (§5.2), and the `classify_worker` management command (§5.3). Runs on PostgreSQL.
  Needs first: the Django app with its `Screenshot` model, from the main `specs/tasks.md`. This task cannot start before that exists.
  Done: tests on PostgreSQL, with a fake `classify()`, check that a pending screenshot becomes `done` with scores and `top`; that an `InvalidImageError` is retried and becomes `failed` after `MAX_ATTEMPTS`; that an unexpected error (for example, a missing image file) is also counted as a failed attempt and does not stop the worker; that `reset_stale()` turns `running` back into `pending`, but turns it into `failed` when it has already used `MAX_ATTEMPTS`; and that two claims at the same time never take the same screenshot. Covers spec §10 question 3.
- [ ] ~~**T-16 Integration guide.**~~ **Replaced** by the AWS pipeline ([aws-pipeline/tasks.md](../aws-pipeline/tasks.md)); do not build.
  Old scope, kept as a record: README section with the database worker loop example (`ClassificationQueue`, `DatabaseClassificationQueue`, and the `classify_worker` command), the `Screenshot` fields it needs, RAM planning, CPU torch install, offline model download, and the warning not to call `classify()` inside a web view (design §5).
  Done: the co-worker follows it in a test Django project without asking questions. Covers AC-5.
- [x] **T-17 Pin model revision.** Set `revision` to the tested HF commit hash in the default config.
  Done: the hash is in the config and noted in `eval/RESULTS.md`. Covers NFR-7.
- [ ] **T-18 Release v0.1.0.** Tag it and build the wheel (or share it as a git dependency).
  Done: the co-worker installs it with one `pip install` command.

## Phase 5 — v2 trained probe

Added 2026-10-19: zero-shot scored 43% on the first real eval set and the best prompts 52%, below AC-1.
A linear layer on the image vectors scored about 80% in a grouped cross-validation run in scratch.

- [x] **T-20 Spec the probe.** spec FR-10, AC-6 and §10 question 5; design §1.2, §2.2, §4.1, §4.7, §8 and §9.
  Done: the spec and design describe the backend, its file, training, and how it is measured.
- [x] **T-21 Training script.** `eval/train_probe.py` per design §2.2 and §8: encodes the labeled set once,
  groups near copies by cosine similarity, picks `C` by 5-fold grouped cross-validation, prints the same
  report as `evaluate.py`, and writes `screen_classifier/probe.npz` trained on the whole set.
  Done: it runs on `eval/data`; the cross-validation report and the grouping threshold are in
  `eval/RESULTS.md`. Covers AC-6 (measured, not yet met or switched).
- [x] **T-22 Probe backend.** `backends/siglip_probe.py` per design §4.7; `backend` and `probe_path` in the
  config; the image-vector code shared with the v1 backend.
  Done: tests check a missing file, a broken file, and each mismatch (categories, model, revision,
  `max_num_patches`) raising `ConfigError`, and that a hand-made tiny file gives the expected scores; a slow
  test runs the real model with the shipped file. Covers FR-10.
- [ ] **T-23 Switch the default.** Under AC-6 as amended 2026-10-19 (the probe beats zero-shot by at
  least 10 points on the same set; on 157 screenshots, 73.9% against 43.9%): `backend: siglip_probe`
  becomes the default, and the Lambda image is rebuilt so the deployed classifier uses it.
  Done: `eval/RESULTS.md` records both numbers, and a classified screenshot on the deployed site shows a
  probe result. Covers AC-6.

## Later / only if needed

- [ ] **T-19 Speed-up:** int8 dynamic quantization or ONNX Runtime, if NFR-1 is missed.
