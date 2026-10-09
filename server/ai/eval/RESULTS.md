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
