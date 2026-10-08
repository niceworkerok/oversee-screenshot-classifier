# Tasks: Screenshot Content Classifier

Related: [spec.md](spec.md) · [design.md](design.md)

Each task lists what it covers (spec IDs) and when it is **done**.
Do them in order inside each phase. Tasks marked (P) can run in parallel with the task before them.

## Phase 0 — Decisions

- [ ] **T-01 Confirm categories.** Review spec §4 and answer the open questions in spec §10.
  Done: the category list and the worker-vs-request choice are written into spec.md.
- [ ] **T-02 Collect eval screenshots.** (P) Get ≥ 20 real screenshots per category and put them in `eval/data/<category>/`. Remove any secrets first.
  Done: folder is filled; a count per category is noted in `eval/README.md`. Covers AC-1.

## Phase 1 — Project skeleton

- [ ] **T-03 Project setup.** `pyproject.toml` (Python ≥ 3.10; deps: `torch` CPU, `transformers`, `pillow`, `numpy`, `pyyaml`; dev: `pytest`, `ruff`, `scikit-learn`), package folder, `README.md` stub.
  Done: `pip install -e .[dev]` works; `pytest` runs (0 tests).
- [ ] **T-04 Errors + config.** `errors.py`, `config.py`, `default_config.yaml` with the prompts in design §2.1. Includes validation rules from design §4.1.
  Done: unit tests for valid config, missing `other`, empty prompts, bad temperature. Covers FR-4, FR-5.
- [ ] **T-05 Image loading.** `image_io.load_image` per design §4.2.
  Done: tests for path, bytes, PIL input, RGBA→RGB, broken bytes, empty bytes, and oversized image. Covers FR-6, NFR-6.

## Phase 2 — v1 zero-shot

- [ ] **T-06 Backend interface.** `backends/base.py` plus a `FakeBackend` for tests.
  Done: the protocol is defined; the fake returns fixed probabilities. Covers FR-9.
- [ ] **T-07 SigLIP zero-shot backend.** `backends/siglip_zero_shot.py` per design §4.4 (prompt ensemble, cached category vectors, NaFlex `max_num_patches`, temperature softmax).
  Done: a slow test on 2–3 sample images gives rows that sum to 1, with the expected top category. Covers FR-1, FR-5.
- [ ] **T-08 ScreenClassifier.** Lazy load with a lock, inference lock, `classify`, `classify_batch`, `warmup`, result formatting with an exact sum of 1.0.
  Done: tests with `FakeBackend` check the JSON shape, rounding, the sum, `top`, and a 10-thread concurrent call. Covers FR-1, FR-2, FR-3, FR-7, AC-2.
- [ ] **T-09 Module API + env config.** `classify / classify_batch / warmup` in `__init__.py`; `SCREEN_CLASSIFIER_CONFIG` env var.
  Done: `from screen_classifier import classify` works in a fresh Python shell.
- [ ] **T-10 CLI.** `python -m screen_classifier img.png [--config] [--download]`.
  Done: prints valid JSON; `--download` fills the HF cache. Covers FR-8.
- [ ] **T-11 Offline check.** Integration test run with `HF_HUB_OFFLINE=1` after `--download`.
  Done: passes. Covers NFR-4, AC-4.

## Phase 3 — Measure and tune v1

- [ ] **T-12 Eval script.** `eval/evaluate.py`: accuracy, per-class report, confusion matrix, log-loss.
  Done: the script runs on `eval/data` and prints a report.
- [ ] **T-13 Benchmark script.** (P) `eval/benchmark.py`: p50/p95 latency and peak RSS for `max_num_patches` ∈ {256, 576, 1024}.
  Done: the results table is saved in `eval/RESULTS.md`. Covers NFR-1, NFR-2, AC-3.
- [ ] **T-14 Tune prompts, patches, temperature.** Use T-12 and T-13 to pick the final defaults.
  Done: the defaults are updated, and accuracy and latency are recorded in `eval/RESULTS.md`. Target: AC-1 v1 (≥ 75%).

## Phase 4 — Hand-off to Django

- [ ] **T-15 Integration guide.** README section with the Celery example, RAM planning, CPU torch install, offline model download, and the gunicorn `--preload` warning (design §5).
  Done: the co-worker follows it in a test Django project without asking questions. Covers AC-5.
- [ ] **T-16 Pin model revision.** Set `revision` to the tested HF commit hash in the default config.
  Done: the hash is in the config and noted in `eval/RESULTS.md`. Covers NFR-7.
- [ ] **T-17 Release v0.1.0.** Tag it and build the wheel (or share it as a git dependency).
  Done: the co-worker installs it with one `pip install` command.

## Phase 5 — v2 trained head (after v1 is in use)

- [ ] **T-18 More labeled data.** Grow to 100+ screenshots per category, ideally from real app traffic.
- [ ] **T-19 Probe training.** `eval/train_probe.py`: extract SigLIP image vectors, train `LogisticRegression`, and export `W`, `b` and the category order to `.npz`.
  Done: on a held-out 20%, it beats v1 accuracy. Target ≥ 90%.
- [ ] **T-20 Probe backend.** `backends/siglip_probe.py` per design §4.5, chosen with `backend: siglip_probe` in config.
  Done: tests pass; the category-order mismatch raises `ConfigError`; the public API is unchanged.
- [ ] **T-21 Release v0.2.0** with the probe file and updated `eval/RESULTS.md`.

## Later / only if needed

- [ ] **T-22 Speed-up:** int8 dynamic quantization or ONNX Runtime, if NFR-1 is missed.
- [ ] **T-23 OCR fusion backend (v3):** if v2 is below target on text-heavy classes.
