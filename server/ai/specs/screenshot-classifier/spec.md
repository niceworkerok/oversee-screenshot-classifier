# Spec: Screenshot Content Classifier

Status: Draft
Owner: engineering@tickerdb.com
Consumer: Django screenshot monitoring app (integrated by a co-worker)

## 1. Summary

A Python module that takes **one screenshot** and returns **a JSON object of category scores**.
Each score is between 0 and 1. All scores **add up to 1**.
The scores tell us what the screen is mostly about.

Example:

```json
{
  "scores": {
    "code": 0.20,
    "doc": 0.60,
    "chat": 0.05,
    "email": 0.00,
    "web": 0.13,
    "other": 0.02
  },
  "top": "doc"
}
```

This means: the screen is mainly a technical doc, with some code on it.

## 2. Goals

- G1. Score a screenshot across a fixed, configurable list of categories.
- G2. Run on **CPU only**. No GPU needed.
- G3. Use a **Hugging Face** model. Run fully **offline** after the first download.
- G4. Be easy to plug into Django: a plain Python function, no Django code inside the module.
- G5. Let us change or improve the model later without changing the public API.

## 3. Non-goals (v1)

- NSFW detection.
- Game detection.
- Reading or storing the text on the screen (no OCR in v1).
- Training or fine-tuning the model itself. Its weights are never changed. Changed 2026-10-19: a small
  linear layer on top of the model's image vectors may be trained (FR-10), because zero-shot scored 43%
  on the first eval set and prompt tuning reached only 52% (`eval/RESULTS.md`).
- Any web server, queue, or database. The Django app owns those.

## 4. Categories (v1 default)

| Key      | Meaning                                                              |
|----------|----------------------------------------------------------------------|
| `code`   | Source code: IDE, code editor, terminal, diff, code review           |
| `doc`    | Technical docs: API reference, README, wiki, manual, tutorial        |
| `chat`   | Text chat: Slack, Teams, Discord, WhatsApp, ChatGPT-style chat       |
| `email`  | Email client or webmail                                              |
| `web`    | Other general websites: news, shopping, search results, dashboards, social media, etc. |
| `other`  | Anything else: desktop, video, images, settings, blank screen        |

- The list is **config-driven**. Adding or removing a category must not need code changes.
- `other` is always present. It catches screens that fit nothing else, so other scores are not forced up.

## 5. Input

The main function accepts any of:

- a file path (`str` or `pathlib.Path`)
- raw bytes (for example, from a Django `UploadedFile` or a database blob)
- a binary file-like object such as `io.BytesIO`
- a `PIL.Image.Image`

Supported formats: PNG, JPEG, WEBP, BMP.
Any size and aspect ratio (for example 1920x1080, 3840x2160, ultra-wide, tall).

## 6. Output

A JSON-serializable `dict`:

```json
{
  "scores": { "<category>": <float 0..1>, ... },
  "top":    "<category with highest score>"
}
```

Rules:

- `scores` has exactly one entry per configured category, in config order.
- Every score is in `[0, 1]`, rounded to 4 decimal places.
- Scores sum to `1.0` (within ±0.001 after rounding).
- `top` is the key with the highest score.

## 7. Functional requirements

- **FR-1** `classify(image) -> dict` returns the output in section 6.
- **FR-2** `classify_batch(images) -> list[dict]` scores many images in one call. It is faster than calling `classify` in a loop.
- **FR-3** The model loads **once per process** and is reused. Loading is lazy (on the first call) or explicit (`warmup()`).
- **FR-4** Categories and their text descriptions come from config (a Python dict or a YAML/JSON file).
- **FR-5** The model id and how much image detail the model uses (`max_num_patches`) are configurable. This is not a limit on input size: screenshots of any size are accepted (section 5). The device is not configurable, because the module runs on CPU only (G2).
- **FR-6** Bad input (not an image, empty bytes, broken file) raises a clear `InvalidImageError`. It must not crash the process.
- **FR-7** Safe to call from many threads in one process (for example, a worker process that uses threads).
- **FR-8** A CLI for quick manual tests: `python -m screen_classifier path/to/shot.png` prints the JSON.
- **FR-9** The scoring backend sits behind one interface, so it can be swapped later without changing the public API.
- **FR-10** (added 2026-10-19) **Trained probe.** A second backend scores screenshots with a small linear
  layer, trained on the labeled screenshots, on top of the same model's image vectors (design §2.2). The
  layer is one file of a few kilobytes. It holds numbers only, never a screenshot, so it may be kept in git
  and shipped in the package. The file names the categories, model, revision and `max_num_patches` it was
  trained with, and loading it with a config that differs in any of them raises `ConfigError`. Adding or
  removing a category still needs no code change, but it needs a new file trained with that list. The output
  (section 6) and the public API do not change.

## 8. Non-functional requirements

- **NFR-1 Latency:** p50 ≤ 500 ms, p95 ≤ 1 s per 1920x1080 image on a 4-core CPU after warmup.
- **NFR-2 Memory:** ≤ 2 GB RAM while the classifier is running (after `load()` has finished). Loading may briefly need more, about 2.2 GB, because the text encoder is held until the category vectors are built (design §4.4); the server must have that much free when the worker starts.
- **NFR-3 Startup:** first load ≤ 30 s from local cache.
- **NFR-4 Offline:** after the model is downloaded once, no network calls (`HF_HUB_OFFLINE=1` works).
- **NFR-5 Python:** 3.10+. Main dependencies: `torch` (CPU build), `transformers`, `pillow`.
- **NFR-6 Privacy:** screenshots are never written to disk or sent over the network by this module.
- **NFR-7 Deterministic:** the same image and config always give the same scores.

## 9. Acceptance criteria

- **AC-1** On the labeled eval set (≥ 20 screenshots per category), **top-1 accuracy ≥ 75%** for v1 zero-shot.
- **AC-2** Every output passes the JSON schema in section 6 (unit test).
- **AC-3** NFR-1 latency is met in a benchmark script on the target server.
- **AC-4** The module runs with `HF_HUB_OFFLINE=1` after a warm cache.
- **AC-5** The co-worker can integrate it in Django with only the steps in the README (no changes inside the module).
- **AC-6** (added 2026-10-19) The trained probe reaches **top-1 accuracy ≥ 75%** on the labeled eval set,
  measured by grouped cross-validation, so a screenshot is never scored by a layer trained on it or on a
  near copy of it (design §8). The probe becomes the default backend only after it meets AC-6 and beats
  zero-shot on the same set. Until then zero-shot stays the default.
  **Amended 2026-10-19:** 75% and 20 screenshots per category stay the goal, but they no longer
  gate the switch. The probe is the default backend whenever its grouped cross-validation accuracy
  beats zero-shot's accuracy on the same set by at least 10 points. Reason: the first sets could not
  reach 20 doc and 20 email screenshots (11 each), and on 157 screenshots the probe scored 73.9%
  against zero-shot's 43.9%, so keeping zero-shot left the deployed classifier much worse while
  waiting. Cost: the deployed accuracy is below the 75% goal and is measured on a small set (doc and
  email at 11), so it may be lower on screens unlike the set. Each retraining records both numbers in
  `eval/RESULTS.md`; if the probe ever falls to within 10 points of zero-shot, the default goes back.

## 10. Decisions (former open questions)

1. Is the category list in section 4 right? Should any be merged (for example `news` into `web`) or split (for example `spreadsheet`, `slides`, `video`)?
   **Decided:** `news` is merged into `web`, because news screens are rare. The other categories stay as
   they are, so v1 has six: `code`, `doc`, `chat`, `email`, `web`, `other`.
2. Where do the labeled screenshots for the eval set come from? Who labels them?
   **Decided:** we make them ourselves. Team members take about 25 screenshots per category (about 150 in
   total) on their own work machines, using test email and chat accounts so no real messages or names
   appear. The person who takes a screenshot labels it by saving it in `eval/data/<category>/`, and a second
   person checks the folders. Screens with two things on them are labeled by what covers most of the
   screen. The set should mix apps, light and dark themes, screen sizes, full and half-screen windows, and
   some hard cases (for example a doc page full of code). The set stays out of git. Real screenshots from the
   monitoring app may be added later, only with the workers' consent and after a privacy check. Public
   screenshot datasets are not used, because they are mostly phone or web-only screens.
3. Will the Django app call this inside the web request, or in a background worker (Celery/RQ)?
   **Decided:** a background worker, built as a simple loop that reads unclassified screenshots from the
   database. No Celery and no task broker in the PoC. The loop sits behind a named interface so it can be
   swapped for Celery later. We build the loop in the Django app, and the database is PostgreSQL. See
   design.md section 5.
   **Replaced:** the background worker is now an AWS Lambda fed by an S3 → SQS queue, described in
   [aws-pipeline/spec.md](../aws-pipeline/spec.md). The database worker loop is not built.
4. Do we need per-monitor or cropped-region scoring, or only the full screenshot?
   **Decided:** per monitor. The desktop agent already sends one screenshot per monitor, so each
   screenshot is classified on its own. The module needs no cropping or splitting.
5. (added 2026-10-19) The labeled set now does two jobs: it trains the probe (FR-10) and it measures it
   (AC-6). Does that change where the screenshots may come from?
   **Decided:** the sources in question 2 still apply, plus screenshots downloaded from a running Oversee
   server. Those are real screens, so they are used only with the consent of the people
   whose screens they are, as question 2 already requires. They stay out of git like the rest of the set;
   only the trained file, which holds no screenshot, is committed.
