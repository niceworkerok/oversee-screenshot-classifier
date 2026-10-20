# Design: Screenshot Content Classifier

Related: [spec.md](spec.md) · [tasks.md](tasks.md)

## 1. Model choice

### 1.1 Options we looked at

| Option | Example HF models | Reads text? | CPU speed (1 image) | Size | Training needed | Notes |
|---|---|---|---|---|---|---|
| **A. Zero-shot image-text (SigLIP 2)** | `google/siglip2-base-patch16-naflex`, `google/siglip2-so400m-patch16-naflex` | A little (layout, some words) | ~0.1–0.5 s | ~1.5 GB (base) | No | Real probabilities, fast, simple |
| B. Zero-shot image-text (CLIP) | `openai/clip-vit-large-patch14` | Very little | ~0.2–0.5 s | ~1.7 GB | No | Older; squashes image to a 224px square, so text is lost |
| C. Vision-language model (VLM) | `Qwen/Qwen2.5-VL-3B-Instruct`, `HuggingFaceTB/SmolVLM2-2.2B-Instruct` | Yes, well | 5–30 s on CPU | 4–8 GB | No | Smart, but too slow on CPU; scores are guesses, not stable |
| D. OCR + text classifier | `microsoft/Florence-2-base` (OCR) + `facebook/bart-large-mnli` | Yes | 2–5 s | ~2 GB | No | Strong on text, weak on screens with little text; two models |

### 1.2 Decision

- **v1 = Option A** (SigLIP 2 NaFlex, zero-shot). No training, fast on CPU, and the scores are real probabilities.
- **v2 = the same model with a trained probe** (added 2026-10-19, spec FR-10). On the first real eval set
  zero-shot scored 43% and the best prompts 52%. The text side is the weak part: to this model a browser
  page is about as close to "a chat app" as to "a website" (cosine gaps near 0.01). The image vectors do
  separate the categories, though: a linear layer trained on them scored about 80% in grouped
  cross-validation (`eval/RESULTS.md`). So v2 keeps the image encoder and replaces the prompts with that layer.

Why **NaFlex**: normal vision models resize every image to a small square (for example 224x224). A 1920x1080 screenshot then becomes blurry and squashed, and the text is gone. NaFlex keeps the aspect ratio and uses a flexible number of patches (`max_num_patches`), so more of the screen layout and text survives. The SigLIP 2 paper reports that NaFlex helps most on document- and OCR-like images, which is what we have.

Why **not a VLM** now: on CPU it is 10–50x slower than SigLIP, and it "writes" numbers instead of computing probabilities.

## 2. How zero-shot scoring works (short lesson)

SigLIP 2 has two encoders:

- an **image encoder**: screenshot → vector (768 numbers for base)
- a **text encoder**: sentence → vector in the **same space**

If an image and a sentence mean the same thing, their vectors point the same way (high cosine similarity).

So for each category we write a few descriptions ("prompts"), turn them into vectors **once at startup**, and compare every screenshot with them:

```
image ──► image encoder ──► img_vec ─┐
                                     ├─► cosine sim × logit_scale ──► logits[C] ──► softmax(logits / T) ──► scores (sum = 1)
prompts ─► text encoder ─► cat_vecs ─┘   (one per category, cached)
```

Steps:

1. **Prompt ensemble.** Each category has 3–6 prompts. We encode them, L2-normalize them, average them per category, and normalize again. Result: one vector per category, `cat_vecs` with shape `[C, D]`. This is computed once and cached.
2. **Image vector.** We encode the screenshot and L2-normalize it: `img_vec` with shape `[D]`.
3. **Logits.** `logits = logit_scale * (cat_vecs @ img_vec)`. SigLIP's `logit_bias` is the same for all categories, so softmax cancels it out and we can skip it.
4. **Softmax with temperature.** `scores = softmax(logits / T)`. `T` (default `1.0`) is tuned on the eval set (section 8). A higher `T` gives softer scores, and a lower `T` gives sharper ones.

Softmax is what makes the scores sum to 1, as the spec requires.

### 2.1 Default prompts (in config, editable)

```yaml
categories:
  code:
    - "a screenshot of source code in a code editor"
    - "a screenshot of an IDE like VS Code or PyCharm with code"
    - "a screenshot of a terminal with command line output"
    - "a screenshot of a code diff or pull request review"
  doc:
    - "a screenshot of technical documentation"
    - "a screenshot of an API reference page"
    - "a screenshot of a README or developer wiki page"
    - "a screenshot of a software tutorial with code examples"
  chat:
    - "a screenshot of a chat app like Slack, Teams or Discord"
    - "a screenshot of a text message conversation"
    - "a screenshot of a conversation with an AI chatbot"
  email:
    - "a screenshot of an email inbox"
    - "a screenshot of an email being read or written in Gmail or Outlook"
  web:
    - "a screenshot of a website"
    - "a screenshot of a news article"
    - "a screenshot of a news website front page with headlines"
    - "a screenshot of an online shopping page"
    - "a screenshot of search engine results"
    - "a screenshot of a web dashboard with charts"
    - "a screenshot of a social media feed"
  other:
    - "a screenshot of a computer desktop"
    - "a screenshot of a video player"
    - "a screenshot of system settings"
    - "a blank screen"
```

Prompt wording matters a lot in zero-shot. We tune prompts using the eval set (task T-12).

### 2.2 How the trained probe scores (v2)

The image side is the same as steps 2 and 4 above. Only the category side changes: instead of one vector
per category built from prompts, a trained weight matrix `W` with shape `[C, D]` and a bias `b` with shape
`[C]` are read from a file.

```
image ──► image encoder ──► img_vec (unit length) ──► W @ img_vec + b ──► logits[C] ──► softmax(logits / T) ──► scores
```

- **Training.** `eval/train_probe.py` encodes every labeled screenshot once and fits a multinomial
  logistic regression (scikit-learn, `class_weight="balanced"` so a small category is not ignored) on the
  unit image vectors. The strength `C` is picked by grouped cross-validation (section 8). The final layer is
  then trained on all labeled screenshots.
- **The file.** `screen_classifier/probe.npz`, a NumPy archive read with `allow_pickle=False`:
  `weights` `[C, D]` float32, `bias` `[C]` float32, `categories` (the keys in order), `model_id`,
  `revision`, `max_num_patches`, and `trained_on` (the image count per category and the date, for
  `RESULTS.md`). For six categories and `D = 768` it is about 20 KB.
- **Why it may be in git.** It holds 6 × 769 numbers, fitted to separate categories. No screenshot, and
  no image vector of one, is stored in it (spec FR-10, NFR-6).
- scikit-learn is used only to train. The runtime needs only NumPy and torch, as before.

## 3. Package layout

```
screen_classifier/
  __init__.py            # public API: classify, classify_batch, warmup, ScreenClassifier, errors
  __main__.py            # CLI: python -m screen_classifier img.png [--config cfg.yaml]
  config.py              # ClassifierConfig dataclass + load_config(path) + DEFAULT_CONFIG
  default_config.yaml    # default categories + prompts (section 2.1)
  probe.npz              # v2 trained layer (section 2.2); in git, holds no screenshot
  errors.py              # ScreenClassifierError, InvalidImageError, ConfigError
  image_io.py            # load_image(src) -> PIL.Image (RGB)
  classifier.py          # ScreenClassifier: owns backend, lock, result formatting
  backends/
    __init__.py
    base.py              # Backend protocol
    siglip_zero_shot.py  # v1
    siglip_probe.py      # v2 (section 4.7)
tests/
  test_image_io.py
  test_config.py
  test_classifier.py     # uses a fake backend, so tests are fast and need no model
  test_integration.py    # real model, marked @pytest.mark.slow
eval/
  data/<category>/*.png  # labeled screenshots (NOT in git)
  evaluate.py            # accuracy, confusion matrix, per-class report
  benchmark.py           # latency p50/p95, memory
  train_probe.py         # v2: grouped cross-validation, then writes probe.npz (section 2.2)
  collect.py             # gathers screenshots into eval/inbox/ for sorting (task T-02)
pyproject.toml
README.md                # install + Django integration guide
```

## 4. Main components

### 4.1 Config (`config.py`)

```python
@dataclass(frozen=True)
class ClassifierConfig:
    model_id: str = "google/siglip2-base-patch16-naflex"
    backend: str = "siglip_zero_shot"
    categories: dict[str, list[str]] = ...    # key -> prompts, ordered
    max_num_patches: int = 576                # NaFlex resolution budget (256 = fast, 1024 = sharper)
    temperature: float = 1.0
    torch_threads: int | None = None          # None = torch default
    revision: str | None = None               # HF commit; None = PINNED_REVISION for the default model
    probe_path: str | None = None             # v2 only; None = the probe.npz shipped in the package
```

- `backend`: `siglip_zero_shot` (v1) or `siglip_probe` (v2, added 2026-10-19). Any other value raises
  `ConfigError`. The default is `siglip_probe` while the probe beats zero-shot by at least 10 points
  on the same set (spec AC-6 as amended 2026-10-19), and `siglip_zero_shot` otherwise.
- With `siglip_probe`, the prompts are not used, but `categories` still sets the keys and their order, and
  must match the file exactly (spec FR-10).

- `revision`: when it is `None` and `model_id` is the default model, it becomes `PINNED_REVISION`, the commit tested in `eval/RESULTS.md` (NFR-7, task T-17). Another model is not pinned, because it does not have that commit. `revision: main` follows the latest version of the default model on purpose.
- `load_config(path)` reads YAML/JSON. It checks that there are ≥ 2 categories, that `other` exists, that each category has ≥ 1 prompt, and that `temperature > 0`. Otherwise it raises `ConfigError`.

### 4.2 Image loading (`image_io.py`)

- Accepts `str | Path | bytes | BytesIO | PIL.Image`.
- Opens with Pillow, calls `ImageOps.exif_transpose`, and converts to `RGB` (this drops alpha, which is common in PNG screenshots).
- Rejects empty, broken, or zero-size images, and images over 50 MP (decompression bomb guard), with `InvalidImageError`.
- Never writes to disk (NFR-6).

### 4.3 Backend interface (`backends/base.py`)

```python
class Backend(Protocol):
    model_id: str
    def load(self) -> None: ...
    def predict_proba(self, images: list[Image.Image]) -> np.ndarray: ...
        # returns shape [N, C], each row sums to 1, columns in config category order
```

Every backend returns probabilities. `ScreenClassifier` only formats them, so it does not care which model is behind them (FR-9).

### 4.4 `SiglipZeroShotBackend` (v1)

- `load()`:
  - `AutoModel.from_pretrained(model_id, revision=..., torch_dtype=torch.float32).eval()`
  - `AutoProcessor.from_pretrained(model_id, revision=...)`
  - Encodes all prompts. Use `padding="max_length", max_length=64`, which SigLIP 2 was trained with. Then builds `cat_vecs` `[C, D]` (section 2, step 1).
  - Caches `logit_scale.exp()`.
  - Frees the text encoder (`model.text_model = None`, then `gc.collect()`). It is only needed for the prompts, and it holds 282M of the model's 375M numbers. This cuts the worker's memory from about 2.15 GB to about 1.07 GB and changes no score. Memory still reaches about 2.2 GB for a moment during `load()`, before the text encoder is freed (task T-13a).
- `predict_proba(images)`:
  - `inputs = processor(images=images, max_num_patches=cfg.max_num_patches, return_tensors="pt")`
  - Under `torch.inference_mode()`: `img = model.get_image_features(**inputs)`, then L2-normalize.
  - `logits = scale * img @ cat_vecs.T` → `softmax(logits / T, dim=-1)` → numpy.

### 4.5 `ScreenClassifier` (`classifier.py`)

```python
class ScreenClassifier:
    def __init__(self, config: ClassifierConfig | None = None): ...
    def warmup(self) -> None: ...                       # loads model, runs one dummy image
    def classify(self, image) -> dict: ...
    def classify_batch(self, images, batch_size=8) -> list[dict]: ...
```

- Lazy load on the first call, guarded by a `threading.Lock` (FR-3).
- Inference runs under a second lock. PyTorch already uses all cores for one call, so running calls in parallel threads only fights for the same CPU. This keeps CPU use predictable and makes the class safe across threads (FR-7). To scale, use more **processes**, not threads.
- Builds the result dict: rounds to 4 decimals, then fixes rounding so the sum is exactly 1.0 by adding the difference to the top score. Also sets `top`.

### 4.6 Module-level API (`__init__.py`)

```python
from screen_classifier import classify, classify_batch, warmup

result = classify("shot.png")        # uses a process-wide default ScreenClassifier
```

- The default instance reads the config path from the env var `SCREEN_CLASSIFIER_CONFIG` if it is set, or else uses the built-in defaults.
- Advanced users create their own `ScreenClassifier(config)`.

### 4.7 `SiglipProbeBackend` (v2, added 2026-10-19)

- `load()`:
  - Reads the probe file first, so a missing or mismatched file fails before the slow model load. It
    raises `ConfigError` if the file is missing or broken, or if its `categories`, `model_id`, `revision` or
    `max_num_patches` differ from the config.
  - Loads the model and processor as in section 4.4, then frees the text encoder at once, because v2 never
    encodes text. Memory while running is the same as v1, about 1.04 GB.
- `predict_proba(images)`: the same image path as section 4.4, then `softmax((img @ W.T + b) / T)`.
- The image-vector code is shared with `SiglipZeroShotBackend`, so training and scoring see exactly the
  same vectors.

## 5. Django integration (for the co-worker)

> **Replaced.** The database worker loop in this section (5.1 to 5.5) is replaced by the AWS
> pipeline in [aws-pipeline/design.md](../aws-pipeline/design.md): S3 sends an event to an SQS queue, and a
> Lambda classifies the screenshot and posts the result to Django. Do not build
> `classify_worker` or `ClassificationQueue`. The section is kept as a record of the earlier
> decision. The deployment notes in 5.4 (CPU torch, offline model) still apply to the Lambda image.

The module has **no Django dependency**. The pattern below lives in the Django app, not in this module.

**Run it in a background worker, not inside the HTTP request.** Model inference takes CPU time and RAM. A separate worker keeps uploads fast, and only the worker loads the model.

**Decision (spec §10, question 3): a simple database worker loop, no Celery.** The PoC has no task broker
(no Redis or RabbitMQ). Instead, the `Screenshot` table itself is the job list. The upload view saves the
screenshot with `classify_status="pending"` and returns at once. A separate worker process picks up pending
rows, classifies them, and saves the scores.

This is a PoC shortcut, so it sits behind a named interface, `ClassificationQueue`. The worker only talks to
that interface. To move to Celery (or another queue) later, write a new implementation and change nothing
else. The shortcut must also be listed in section 12 of the main `specs/design.md`.

**Database: PostgreSQL.** The Django app uses PostgreSQL, not SQLite. This replaces the PoC's SQLite
shortcut for the whole Django app, so section 12 of the main `specs/design.md` must be updated to match.
PostgreSQL locks single rows, not the whole database, so uploads and the worker do not block each other and
no busy-timeout setting is needed (that is a SQLite-only problem). The worker uses `SELECT ... FOR UPDATE
SKIP LOCKED` to take a job, which stays safe if more than one worker runs later.

The worker loop is built by us in the Django app (task T-15), not by the module.

### 5.1 Model fields

The `Screenshot` model needs these fields for the worker:

| Field | Type | Meaning |
|---|---|---|
| `classify_status` | `CharField`, default `"pending"`, indexed | `pending`, `running`, `done`, or `failed` |
| `classify_attempts` | `PositiveSmallIntegerField`, default `0` | How many times the worker has started on it (counted when claimed) |
| `classify_error` | `TextField`, blank | Last error message, if any |
| `category_scores` | `JSONField`, null | The `scores` dict from `classify()` |
| `top_category` | `CharField`, blank | The `top` value from `classify()` |

### 5.2 The queue interface

```python
# monitoring/classification_queue.py
from typing import Protocol

from django.db import transaction

MAX_ATTEMPTS = 3

class ClassificationQueue(Protocol):
    def reset_stale(self) -> None: ...                    # running -> pending (or failed), after a crash
    def claim_next(self) -> "Screenshot | None": ...      # take one pending screenshot, count the attempt
    def mark_done(self, shot, result: dict) -> None: ...
    def mark_failed(self, shot, error: str) -> None: ...


class DatabaseClassificationQueue:
    """PoC shortcut: uses the Screenshot table as the job list (no broker)."""

    def reset_stale(self):
        # The attempt was already counted in claim_next, so a screenshot that keeps crashing the
        # worker (for example, killed for using too much memory) stops after MAX_ATTEMPTS.
        running = Screenshot.objects.filter(classify_status="running")
        running.filter(classify_attempts__gte=MAX_ATTEMPTS).update(
            classify_status="failed", classify_error="worker stopped while classifying"
        )
        running.update(classify_status="pending")

    def claim_next(self):
        # FOR UPDATE SKIP LOCKED (PostgreSQL): a row another worker is taking is skipped, not waited on,
        # so a screenshot is never classified twice.
        with transaction.atomic():
            shot = (
                Screenshot.objects.select_for_update(skip_locked=True)
                .filter(classify_status="pending")
                .order_by("id")
                .first()
            )
            if shot is None:
                return None
            shot.classify_status = "running"
            shot.classify_attempts += 1
            shot.save(update_fields=["classify_status", "classify_attempts"])
            return shot

    def mark_done(self, shot, result):
        shot.category_scores = result["scores"]
        shot.top_category = result["top"]
        shot.classify_status = "done"
        shot.classify_error = ""
        shot.save(update_fields=["category_scores", "top_category", "classify_status", "classify_error"])

    def mark_failed(self, shot, error):
        shot.classify_error = error
        shot.classify_status = "pending" if shot.classify_attempts < MAX_ATTEMPTS else "failed"
        shot.save(update_fields=["classify_error", "classify_status"])
```

### 5.3 The worker loop

The worker is a Django management command, run as its own process: `python manage.py classify_worker`.

```python
# monitoring/management/commands/classify_worker.py
import logging
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

import screen_classifier
from monitoring.classification_queue import DatabaseClassificationQueue

POLL_SECONDS = 2

logger = logging.getLogger(__name__)

class Command(BaseCommand):
    help = "Classify pending screenshots, one at a time."

    def handle(self, *args, **options):
        screen_classifier.warmup()                  # load the model once, before the loop
        queue = DatabaseClassificationQueue()
        queue.reset_stale()                         # rows left "running" by a crashed worker

        while True:
            close_old_connections()                 # drop a broken or too-old PostgreSQL connection
            shot = queue.claim_next()
            if shot is None:
                time.sleep(POLL_SECONDS)            # nothing to do; check again soon
                continue
            try:
                with shot.image.open("rb") as f:
                    result = screen_classifier.classify(f.read())
            except screen_classifier.ScreenClassifierError as e:
                queue.mark_failed(shot, str(e))     # expected: bad image, model not downloaded
            except Exception as e:                  # unexpected: missing file, storage or torch error
                logger.exception("classifying screenshot %s failed", shot.pk)
                queue.mark_failed(shot, f"{type(e).__name__}: {e}")
            else:
                queue.mark_done(shot, result)
```

How it behaves:

- A new upload waits at most about `POLL_SECONDS` plus one classification (~0.5 s) before it has scores.
- A screenshot that fails is tried again, up to `MAX_ATTEMPTS` times. After that it stays `failed` with the error saved, so a person can look at it.
- One bad screenshot must never stop the worker. Any error from reading the file or classifying it (for
  example, a missing file or a torch error on a strange image) is caught and counted as a failed attempt.
  Unexpected errors are also logged with their stack trace. The `try` block holds no database calls on
  purpose.
- Database errors happen outside the `try` block (in `claim_next`, `mark_done`, `mark_failed`), so they are
  not caught. The process stops, and the process manager restarts it.
- The attempt is counted when the screenshot is claimed, not when it fails. So if a screenshot kills the
  whole process (for example, out of memory), the restart does not loop forever: `reset_stale()` marks it
  `failed` once it has used up `MAX_ATTEMPTS`.
- The worker is a long-running process. Django normally closes database connections at the end of each web request, but a worker has no requests, so `close_old_connections()` runs on every loop. It replaces a connection that PostgreSQL has closed (for example after a database restart) instead of failing on it.
- `reset_stale()` at start-up is only safe with **one** worker process, because it would also reset rows that another live worker is working on. Run one worker in the PoC. `SKIP LOCKED` already makes claiming safe for several workers; only `reset_stale()` would need to change (for example, reset only rows that have been `running` for more than a few minutes).

### 5.4 Notes for deployment

- **The worker process loads its own copy of the model.** It uses about 1.1 GB while running, but needs about 2.2 GB free for a moment while it loads (section 4.4). Web processes never load it. Run one worker per machine, and set `torch_threads` to the number of CPU cores.
- Keep the worker running with the process manager you already use (for example systemd, supervisor, or a Windows service), with restart on failure.
- Do **not** call `classify()` inside a web view. That would load the model in every gunicorn worker and add about 0.5 s to each upload.
- Download the model during the build or deploy step (`python -m screen_classifier --download`), then run with `HF_HUB_OFFLINE=1` (NFR-4). Set `HF_HOME` to a persistent path.
- Use the CPU-only PyTorch wheel (`--index-url https://download.pytorch.org/whl/cpu`). It is much smaller than the CUDA build.

### 5.5 Moving to Celery later

Write a `CeleryClassificationQueue` (or replace the loop with a Celery task) that keeps the same steps: load the
model once per worker process, classify, then mark the screenshot done or failed. This needs a broker such as
Redis, so the main `specs/design.md` section 12 must be updated at the same time.

## 6. Performance plan (CPU)

- Text vectors are computed **once** at load, so each request only runs the image encoder. The text encoder is then freed, which about halves the memory (section 4.4).
- `max_num_patches` is the main speed/accuracy knob: 256 is fastest, 576 is the default, 1024 gives sharper text but is ~2x slower. We pick the value with `eval/benchmark.py`.
- `classify_batch` groups images (batch size 8) for better throughput.
- Optional later: dynamic int8 quantization (`torch.ao.quantization.quantize_dynamic` on Linear layers) or ONNX Runtime export. Use these only if NFR-1 is not met, and re-check accuracy after.

## 7. Error handling

| Case | Behavior |
|---|---|
| Not an image / broken / empty | `InvalidImageError` (subclass of `ScreenClassifierError`) |
| Bad config | `ConfigError` at load time |
| Model not in cache and offline | `ScreenClassifierError` with a clear message on how to download |

The module never catches and hides errors silently. The caller decides whether to retry or mark the screenshot as failed. In the AWS pipeline that is the Lambda handler ([aws-pipeline/design.md §3.2](../aws-pipeline/design.md#32-what-the-handler-does)).

## 8. Evaluation and calibration

- **Eval set:** `eval/data/<category>/*.png`, with about 25 (at least 20) screenshots per category, taken by the team on work machines with test accounts and labeled by folder (spec §10, question 2). Keep it out of git.
- `eval/evaluate.py` reports top-1 accuracy, per-class precision/recall, a confusion matrix, and the mean score of the true class.
- **Tuning loop for v1:** change prompts, then re-run evaluate, then look at the confusion matrix. Tune `temperature` by minimizing log-loss on the eval set (a simple grid search over 0.25–4).
- **Measuring v2 (added 2026-10-19).** The probe learns from the same labeled set, so `evaluate.py` on
  that set would score it on its own training data and look far better than it is. `train_probe.py`
  measures it with 5-fold grouped cross-validation instead: each fold is scored by a layer trained on the
  other four. Screenshots taken seconds apart are near copies, so they are put in one group and never
  split across folds. Groups are found from the image vectors, not the file names: two screenshots whose
  vectors have a cosine similarity of 0.95 or more belong to the same group (the 0.95 is checked against
  the set and noted in `RESULTS.md`). The script prints the same report as `evaluate.py`, and that number
  is what spec AC-6 is judged on.

## 9. Risks

| Risk | Mitigation |
|---|---|
| Zero-shot mixes up `doc` / `web` | Prompt tuning; when that is not enough, the trained probe (section 2.2) |
| The probe learns the few sites and apps in the labeled set, not the categories | Grouped cross-validation (section 8); a set that mixes many apps and sites (spec §10, question 2); retrain as the set grows |
| Category list changes later | Config-driven; only the config file changes |
| RAM use with many workers | Text encoder freed after load (~1.1 GB per worker, ~2.2 GB peak while loading); one worker process per machine; more threads per process |
| HF model updated upstream changes results | Pin `revision` to a commit hash (NFR-7) |
| Very tall or ultra-wide screenshots | NaFlex keeps aspect ratio; patch budget caps the cost |
