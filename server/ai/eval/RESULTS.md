# Results

Numbers measured for the screenshot classifier. Each section says which machine and which
settings it used, so later runs can be compared with it.

## Speed and memory (T-13)

Measured on 2026-10-09 with `python eval/benchmark.py --threads 4 --runs 50` and
`HF_HUB_OFFLINE=1`.

- Machine: developer laptop, Intel Core i7-10750H (6 cores, 12 threads), 31.7 GB RAM, Windows 10.
  This is **not** the target server, so AC-3 (the benchmark on the target server) is still open.
- torch limited to 4 threads, to match the 4-core CPU in NFR-1.
- Model: `google/siglip2-base-patch16-naflex`, revision `b53b807d3a2d5e2b3911292f2d69e5341cdc064c`.
  This revision is pinned as `PINNED_REVISION` in `screen_classifier/config.py` (T-17), so every
  result in this file comes from the same model files.
- Images: the four drawn 1920x1080 PNG screens in `benchmark.py` (code, text page, chat, blank).
  The eval set from T-02 is not collected yet. Speed depends on the image size and
  `max_num_patches`, not on what the screen shows, so drawn screens give fair timings.
- Each time covers one `classify()` call on PNG bytes, including decoding, after a warm-up.

| max_num_patches | runs | load (s) | p50 (ms) | p95 (ms) | mean (ms) | peak RAM (MB) |
|---:|---:|---:|---:|---:|---:|---:|
| 256 | 50 | 8.2 | 218 | 270 | 223 | 2186 |
| 576 | 50 | 8.4 | 536 | 656 | 551 | 2192 |
| 1024 | 50 | 8.9 | 1075 | 1239 | 1085 | 2182 |

Against the targets:

- NFR-1 (p50 ≤ 500 ms, p95 ≤ 1 s): 256 passes. 576, the current default, misses p50 by 36 ms
  but passes p95. 1024 misses both.
- NFR-2 (≤ 2 GB RAM): all three miss, at about 2.19 GB. This is not a short spike while
  loading: a separate check showed 234 MB after the imports, 2164 MB after loading the model,
  and 2180 MB after 20 calls. `max_num_patches` barely changes memory, because the model
  weights take most of it.
- NFR-3 (load ≤ 30 s from the local cache): passes, about 8–9 s.

The choice of `max_num_patches` is made in T-14, together with the accuracy numbers from T-12.

## After freeing the text encoder (T-13a)

Measured on 2026-10-09, same machine, command, and settings as above. The benchmark now also
reports the memory held after the timed runs, next to the peak.

| max_num_patches | runs | load (s) | p50 (ms) | p95 (ms) | mean (ms) | peak RAM (MB) | RAM after runs (MB) |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 256 | 50 | 8.7 | 248 | 308 | 255 | 2174 | 1039 |
| 576 | 50 | 9.2 | 562 | 632 | 566 | 2172 | 1040 |
| 1024 | 50 | 9.8 | 1147 | 1328 | 1174 | 2172 | 1038 |

- Memory while running is about 1.04 GB, down from about 2.18 GB. This meets NFR-2, which
  counts the memory while running. The peak is still about 2.17 GB, for a moment during
  loading, which NFR-2 allows; the server needs that much free when the worker starts.
- The scores did not change: a slow test checks them against the full model's own scoring.
- The times are 5–14% slower than the first run. The image encoder did not change, so this is
  most likely normal variation on a laptop (heat, other programs). It shows how much one run
  can move: 576 now misses NFR-1's p50 by 62 ms instead of 36 ms. Repeat the benchmark on the
  target server before deciding.

## First accuracy baseline (T-12)

Measured on 2026-10-19 with `python eval/evaluate.py` and `HF_HUB_OFFLINE=1`, using the default
config (the prompts in `default_config.yaml`, `max_num_patches` 576), on the same model revision.

- Data: 124 screenshots from `eval/collect.py`, taken on one developer machine with two displays
  during about 45 minutes of work on 2026-10-19, and sorted by hand. Per category: code 30,
  doc 16, chat 20, email 6, web 29, other 23. Email and doc are below the 20 that T-02 asks for.
- The pictures were taken every 30 s, so many are near copies of the same screen. The set holds
  fewer different screens than 124, and one screen can move the score by several points.

**Top-1 accuracy: 54.0%** (67 of 124). This misses the AC-1 v1 target of 75%.
Mean score of the true category: 0.418. Log-loss: 1.999.

| category | images | precision | recall | F1 |
|---|---:|---:|---:|---:|
| code | 30 | 0.65 | 1.00 | 0.79 |
| doc | 16 | 0.26 | 0.75 | 0.39 |
| chat | 20 | 0.78 | 0.70 | 0.74 |
| email | 6 | 0.75 | 1.00 | 0.86 |
| web | 29 | 0.00 | 0.00 | 0.00 |
| other | 23 | 0.83 | 0.22 | 0.34 |

Rows are the true category; columns are the predicted one.

| true \ predicted | code | doc | chat | email | web | other |
|---|---:|---:|---:|---:|---:|---:|
| code | 30 | 0 | 0 | 0 | 0 | 0 |
| doc | 3 | 12 | 0 | 1 | 0 | 0 |
| chat | 4 | 2 | 14 | 0 | 0 | 0 |
| email | 0 | 0 | 0 | 6 | 0 | 0 |
| web | 7 | 17 | 4 | 0 | 0 | 1 |
| other | 2 | 15 | 0 | 1 | 0 | 5 |

What the wrong guesses show, from looking at some of them:

- The model never guessed `web`, for any picture. Web pages full of text, such as a project page
  on a freelancing site, went to `doc`. Dark product pages with a command line on them went to
  `code`. The `web` prompts describe news, shopping and social feeds, which these pages are not.
- Most `other` pictures are File Explorer windows, and they went to `doc`. No `other` prompt
  describes a file manager.
- The 57 wrong guesses come mostly from these two groups (web 29 wrong, other 18 wrong), so the
  prompts for `web` and `other` are the first thing for T-14 to change.
