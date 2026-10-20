# screen-classifier

Scores one screenshot across a fixed list of content categories (`code`, `doc`, `chat`, `email`,
`web`, `other`) and returns scores that sum to 1. Runs on CPU only, offline after the first model
download. The spec is in [`specs/screenshot-classifier/`](specs/screenshot-classifier/spec.md).

```python
import screen_classifier

result = screen_classifier.classify(image_bytes)
# {"scores": {"code": 0.2, "doc": 0.6, "chat": 0.05, "email": 0.0, "web": 0.13, "other": 0.02},
#  "top": "doc"}
```

Status: v0.1 in progress. Accuracy is not measured yet (tasks T-12 and T-14 need the labeled
screenshots from T-02).

## Using it in Django

> **Replaced.** Django no longer runs the classifier. Screenshots are classified on AWS by a
> Lambda that posts the result back to Django, as described in
> [specs/aws-pipeline/design.md](specs/aws-pipeline/design.md). Steps 4 and 5 below (the
> `classify_worker` loop and planning its machine) are not built. Steps 1 to 3 still describe how
> the package is installed and called, which the Lambda image follows.

This section is the integration guide (task T-16). It follows
[design §5](specs/screenshot-classifier/design.md#5-django-integration-for-the-co-worker). Read
[Check against the main design](#check-against-the-main-design) before you start, because a few
names here differ from the main `specs/design.md`.

### 1. Install

The package has no Django code, so it installs like any other library. Install the CPU-only
build of torch **first**. On Linux the default torch from PyPI includes CUDA and is several GB.

With pip, from the repository root:

```bash
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install ./server/ai
```

The server uses uv. Adding the package with `uv add` would pull the default (CUDA) torch, so
point torch at the CPU index in `server/pyproject.toml` first. This setup is not tested yet:

```toml
[tool.uv.sources]
torch = { index = "pytorch-cpu" }

[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true
```

```bash
cd server
uv add ./ai
```

### 2. Download the model at deploy time

The model is about 1.5 GB. Download it during the build or deploy step, on a machine with
internet, into a folder that survives restarts:

```bash
export HF_HOME=/var/lib/oversee/hf            # any persistent folder
python -m screen_classifier --download         # downloads, then checks the model loads
```

Then run the worker with **both** of these set:

```bash
export HF_HOME=/var/lib/oversee/hf
export HF_HUB_OFFLINE=1
```

Without `HF_HUB_OFFLINE=1`, every model load tries to reach Hugging Face 6 times before it falls
back to the cache (measured in task T-11). With it, there are no network calls. If the model is
missing while offline, loading fails with a `ScreenClassifierError` that says to run
`--download` first.

The model version is pinned to the tested commit, so a change on Hugging Face cannot quietly
change the scores.

### 3. The API

```python
import screen_classifier

screen_classifier.warmup()                     # load the model now (about 8-9 s)
result = screen_classifier.classify(src)       # one screenshot
results = screen_classifier.classify_batch([src1, src2, ...])
```

- `src` can be a file path, `bytes`, a binary file object, or a Pillow image.
- The result is a plain dict: `scores` (one entry per category, in config order, rounded to 4
  places, summing to exactly 1) and `top` (the category with the highest score).
- Every error the package raises on purpose is a `screen_classifier.ScreenClassifierError`. A
  bad image (empty, broken, unsupported format, or over 50 megapixels) raises its subclass
  `InvalidImageError`. A missing file raises the normal `FileNotFoundError`.
- The functions are safe to call from several threads. They share one model per process.

**Do not call `classify()` inside a web view.** That loads the model into every gunicorn worker
and adds about half a second to each upload. Run it in a separate worker process (step 4).
Importing `screen_classifier` is fine anywhere: it does not load torch until the model is needed.

Settings are optional. To change them, write a YAML file and point to it:

```yaml
# classifier.yaml - every key is optional
max_num_patches: 576     # image detail: 256 is faster, 1024 is sharper
torch_threads: 4         # set to the number of CPU cores
backend: siglip_probe    # default: the trained layer; siglip_zero_shot uses the prompts instead
probe_path: probe.npz    # with siglip_probe: a file from eval/train_probe.py; default: the shipped one
```

```bash
export SCREEN_CLASSIFIER_CONFIG=/etc/oversee/classifier.yaml
```

### 4. The worker loop (replaced, do not build)

The upload view saves the screenshot with `classify_status="pending"` and returns at once. A
separate worker process, `python manage.py classify_worker`, picks up pending rows, classifies
them, and saves the scores. There is no task broker; the `Screenshot` table is the job list.

**Fields on `Screenshot`:**

| Field | Type | Meaning |
|---|---|---|
| `classify_status` | `CharField`, default `"pending"`, indexed | `pending`, `running`, `done`, or `failed` |
| `classify_attempts` | `PositiveSmallIntegerField`, default `0` | How many times the worker has started on it (counted when claimed) |
| `classify_error` | `TextField`, blank | Last error message, if any |
| `category_scores` | `JSONField`, null | The `scores` dict from `classify()` |
| `top_category` | `CharField`, blank | The `top` value from `classify()` |

**The queue interface.** The worker only talks to `ClassificationQueue`, so the database version
can be replaced by Celery later without touching the loop.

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

**The management command:**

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
            close_old_connections()                 # drop a broken or too-old database connection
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

- A new upload gets its scores after at most about 2 s of polling plus one classification.
- A failed screenshot is tried again, up to `MAX_ATTEMPTS` (3) times, then stays `failed` with
  its error saved, so a person can look at it.
- One bad screenshot never stops the worker: any error from reading or classifying the file is
  caught and counted as a failed attempt. The `try` block holds no database calls on purpose.
- A database error stops the process. Your process manager restarts it.
- The attempt is counted when the screenshot is claimed, so a screenshot that crashes the whole
  process (for example, out of memory) is marked `failed` after 3 restarts instead of looping.
- Run **one** worker. `reset_stale()` at start-up would also reset rows another live worker is
  working on.

### 5. Plan the machine (replaced, do not build)

| | Measured on a 6-core laptop, torch at 4 threads |
|---|---|
| Memory while running | about 1.04 GB |
| Memory for a moment while loading | about 2.2 GB |
| Load time from the local cache | about 8–9 s |
| One screenshot (1920x1080, `max_num_patches` 576) | about 0.54–0.56 s (median) |

- Web processes never load the model. Only the worker does.
- Run one worker per machine, keep it running with your process manager (systemd, supervisor,
  or a Windows service) with restart on failure, and set `torch_threads` to the number of cores.
- These numbers are from a laptop, not the target server. Run `python eval/benchmark.py` on the
  server to get its own numbers. The full tables are in [`eval/RESULTS.md`](eval/RESULTS.md).

### Check against the main design

This guide follows our design §5. The main `specs/design.md` differs in these places, so adapt
the code above where they disagree:

- **Database.** The worker uses `SELECT ... FOR UPDATE SKIP LOCKED`, which needs PostgreSQL. The
  main design still uses SQLite for the PoC (its §12). On SQLite, Django ignores
  `select_for_update()`, which is only safe because just one worker runs.
- **Reading the image.** The command reads `shot.image`. In the main design, a `Screenshot` has
  no image field: its file is reached through `asset` (an `ImageAsset`) and the `BlobStore`
  interface. Read the bytes through `BlobStore` instead.
- **Which rows to classify.** In the main design, a `Screenshot` exists before its upload is
  finished (`upload_state` is `pending`, and `asset` is null). `claim_next()` should only take
  rows with `upload_state="complete"`.
- **Background work.** The main design already has a `TaskRunner` interface for background
  tasks. Decide whether `ClassificationQueue` stays separate or becomes part of it, and list the
  shortcut in the main design §12.
- **Requirement and disclosure.** The main `specs/spec.md` does not have a requirement for
  classifying screenshots yet. The constitution (P1, P4) asks that collected data is named by a
  requirement and that monitored people can see what is captured, so the classification scores
  should be in both.

## Development setup

Python 3.10 or newer.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate

# CPU-only torch. On Linux the default PyPI wheel includes CUDA and is much larger.
pip install torch --index-url https://download.pytorch.org/whl/cpu

pip install -e .[dev]
pytest
```

`pytest` skips the slow tests, which load the real model. Run them with `pytest -m slow`. The
first run downloads the model (about 1.5 GB) into the Hugging Face cache.

Lint and type checks:

```bash
ruff check .
ruff format --check .
mypy
```
