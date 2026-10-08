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
| **E. SigLIP 2 features + small trained head** | same as A | A little | same as A | same + a few KB | Yes, a few hundred labeled shots | Best accuracy for our real screenshots; still fast |

### 1.2 Decision

- **v1 = Option A** (SigLIP 2 NaFlex, zero-shot). No training, fast on CPU, and the scores are real probabilities.
- **v2 = Option E** (same model, plus a small trained head). We train it once we have labeled screenshots. This fixes most mix-ups like `doc` vs `web` vs `code`.
- **v3 (only if needed) = A/E + OCR text features.** We add this only if v2 misses the accuracy target.

Why **NaFlex**: normal vision models resize every image to a small square (for example 224x224). A 1920x1080 screenshot then becomes blurry and squashed, and the text is gone. NaFlex keeps the aspect ratio and uses a flexible number of patches (`max_num_patches`), so more of the screen layout and text survives. The SigLIP 2 paper reports that NaFlex helps most on document- and OCR-like images, which is what we have.

Why **not a VLM** now: on CPU it is 10–50x slower than SigLIP, and it "writes" numbers instead of computing probabilities. We keep it as a possible future backend (see section 9).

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
  news:
    - "a screenshot of a news article"
    - "a screenshot of a news website front page with headlines"
  web:
    - "a screenshot of a website"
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

## 3. Package layout

```
screen_classifier/
  __init__.py            # public API: classify, classify_batch, warmup, ScreenClassifier, errors
  __main__.py            # CLI: python -m screen_classifier img.png [--config cfg.yaml]
  config.py              # ClassifierConfig dataclass + load_config(path) + DEFAULT_CONFIG
  default_config.yaml    # default categories + prompts (section 2.1)
  errors.py              # ScreenClassifierError, InvalidImageError, ConfigError
  image_io.py            # load_image(src) -> PIL.Image (RGB)
  classifier.py          # ScreenClassifier: owns backend, lock, result formatting
  backends/
    __init__.py
    base.py              # Backend protocol
    siglip_zero_shot.py  # v1
    siglip_probe.py      # v2 (trained head)
tests/
  test_image_io.py
  test_config.py
  test_classifier.py     # uses a fake backend, so tests are fast and need no model
  test_integration.py    # real model, marked @pytest.mark.slow
eval/
  data/<category>/*.png  # labeled screenshots (NOT in git if private)
  evaluate.py            # accuracy, confusion matrix, per-class report
  benchmark.py           # latency p50/p95, memory
  train_probe.py         # v2: train the head
pyproject.toml
README.md                # install + Django integration guide
```

## 4. Main components

### 4.1 Config (`config.py`)

```python
@dataclass(frozen=True)
class ClassifierConfig:
    model_id: str = "google/siglip2-base-patch16-naflex"
    backend: str = "siglip_zero_shot"         # or "siglip_probe"
    categories: dict[str, list[str]] = ...    # key -> prompts, ordered
    max_num_patches: int = 576                # NaFlex resolution budget (256 = fast, 1024 = sharper)
    temperature: float = 1.0
    probe_path: str | None = None             # v2 only: path to .npz head
    torch_threads: int | None = None          # None = torch default
    revision: str | None = None               # pin HF model commit for reproducible results
```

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
- `predict_proba(images)`:
  - `inputs = processor(images=images, max_num_patches=cfg.max_num_patches, return_tensors="pt")`
  - Under `torch.inference_mode()`: `img = model.get_image_features(**inputs)`, then L2-normalize.
  - `logits = scale * img @ cat_vecs.T` → `softmax(logits / T, dim=-1)` → numpy.

### 4.5 `SiglipProbeBackend` (v2)

- Uses the same image vector as v1 (no text encoder needed at runtime).
- Head = multinomial logistic regression: `probs = softmax(img_vec @ W + b)`.
- `W` `[D, C]`, `b` `[C]`, and the category order are saved in an **`.npz`** file. We do not use pickle or joblib, because loading those can run code.
- Trained by `eval/train_probe.py` with scikit-learn `LogisticRegression` on embeddings of the labeled screenshots. Only `W` and `b` are exported.
- Optional: start the head from the zero-shot `cat_vecs` so it works with very little data.

### 4.6 `ScreenClassifier` (`classifier.py`)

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

### 4.7 Module-level API (`__init__.py`)

```python
from screen_classifier import classify, classify_batch, warmup

result = classify("shot.png")        # uses a process-wide default ScreenClassifier
```

- The default instance reads the config path from the env var `SCREEN_CLASSIFIER_CONFIG` if it is set, or else uses the built-in defaults.
- Advanced users create their own `ScreenClassifier(config)`.

## 5. Django integration (for the co-worker)

The module has **no Django dependency**. Recommended pattern:

**Run it in a background worker, not inside the HTTP request.** Model inference takes CPU time and RAM. A Celery/RQ worker keeps web requests fast.

```python
# monitoring/tasks.py
from celery import shared_task
from celery.signals import worker_process_init
import screen_classifier

@worker_process_init.connect
def _load_model(**_):
    screen_classifier.warmup()          # load once per worker process

@shared_task
def classify_screenshot(screenshot_id: int):
    shot = Screenshot.objects.get(pk=screenshot_id)
    with shot.image.open("rb") as f:
        result = screen_classifier.classify(f.read())
    shot.category_scores = result["scores"]   # JSONField
    shot.top_category = result["top"]
    shot.save(update_fields=["category_scores", "top_category"])
```

Notes for deployment:

- **Each process loads its own copy of the model (~1.5 GB).** Plan RAM as `workers × 1.5 GB`. Start with Celery `--concurrency=1` or `2` per machine, and give each worker `torch_threads = cores / workers`.
- Do **not** load the model in the gunicorn master with `--preload`. After a fork, PyTorch's thread pool can hang. Load it in the worker process (as above).
- Download the model during the build or deploy step (`python -m screen_classifier --download`), then run with `HF_HUB_OFFLINE=1` (NFR-4). Set `HF_HOME` to a persistent path.
- Use the CPU-only PyTorch wheel (`--index-url https://download.pytorch.org/whl/cpu`). It is much smaller than the CUDA build.

If a worker is not possible, calling `classify()` inside a view works, but it adds about 0.5 s to the request and the model must be loaded in each gunicorn worker.

## 6. Performance plan (CPU)

- Text vectors are computed **once** at load, so each request only runs the image encoder.
- `max_num_patches` is the main speed/accuracy knob: 256 is fastest, 576 is the default, 1024 gives sharper text but is ~2x slower. We pick the value with `eval/benchmark.py`.
- `classify_batch` groups images (batch size 8) for better throughput.
- Optional later: dynamic int8 quantization (`torch.ao.quantization.quantize_dynamic` on Linear layers) or ONNX Runtime export. Use these only if NFR-1 is not met, and re-check accuracy after.

## 7. Error handling

| Case | Behavior |
|---|---|
| Not an image / broken / empty | `InvalidImageError` (subclass of `ScreenClassifierError`) |
| Bad config | `ConfigError` at load time |
| Model not in cache and offline | `ScreenClassifierError` with a clear message on how to download |
| Probe file category order ≠ config | `ConfigError` |

The module never catches and hides errors silently. The Django task decides whether to retry or mark the screenshot as failed.

## 8. Evaluation and calibration

- **Eval set:** `eval/data/<category>/*.png`, with ≥ 20 (better 50+) real screenshots per category from the monitoring app. Labeled by a person. Keep it private, and do not commit customer screenshots.
- `eval/evaluate.py` reports top-1 accuracy, per-class precision/recall, a confusion matrix, and the mean score of the true class.
- **Tuning loop for v1:** change prompts, then re-run evaluate, then look at the confusion matrix. Tune `temperature` by minimizing log-loss on the eval set (a simple grid search over 0.25–4).
- **v2:** split the data 80/20 (stratified), train the probe, and report on the 20%. Ship v2 only if it beats v1 on the same split.

## 9. Future backends (out of scope for v1)

- **OCR fusion (v3):** run OCR (for example Florence-2 `<OCR>` task), embed the text with a small sentence model, concatenate it with the image vector, and feed the result into the probe. This costs about +1–3 s on CPU per image.
- **VLM backend:** `Qwen2.5-VL-3B` or similar, reading token probabilities for each category name. Only worth it if we get a GPU.

Both fit the `Backend` interface without API changes.

## 10. Risks

| Risk | Mitigation |
|---|---|
| Zero-shot mixes up `doc` / `web` / `news` | Prompt tuning; then v2 probe |
| Category list changes later | Config-driven; v2 needs a retrain only for the head (minutes) |
| RAM use with many workers | Few worker processes; more threads per process |
| HF model updated upstream changes results | Pin `revision` to a commit hash (NFR-7) |
| Very tall or ultra-wide screenshots | NaFlex keeps aspect ratio; patch budget caps the cost |
