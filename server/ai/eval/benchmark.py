"""Latency and memory benchmark (task T-13; spec NFR-1, NFR-2, NFR-3, AC-3).

    python eval/benchmark.py                       # drawn 1920x1080 screens
    python eval/benchmark.py --threads 4           # match NFR-1's 4-core CPU
    python eval/benchmark.py --images eval/data    # real screenshots instead

Each max_num_patches setting runs in its own child process, so the peak
memory number belongs to that setting alone. The child loads the model
(timed), warms it up, then times classify() on PNG bytes, so decoding is
included, as it is for the Django worker. The parent prints a Markdown table
for eval/RESULTS.md.
"""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import os
import platform
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

DEFAULT_PATCHES = (256, 576, 1024)
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


@dataclass
class Measurement:
    max_num_patches: int
    runs: int
    load_s: float
    p50_ms: float
    p95_ms: float
    mean_ms: float
    peak_rss_mb: float
    # Memory after the timed runs. The peak can be higher, because loading
    # holds the text encoder for a moment before it is freed (T-13a).
    rss_after_mb: float | None


def summarize(times_s: Sequence[float]) -> tuple[float, float, float]:
    """Return p50, p95, and mean in milliseconds."""
    ms = np.asarray(times_s) * 1000
    return float(np.percentile(ms, 50)), float(np.percentile(ms, 95)), float(ms.mean())


def memory_bytes() -> tuple[int | None, int]:
    """RAM this process holds now, and the most it has held at one time.

    "Now" is None on macOS, which only reports the peak.
    """
    if sys.platform == "win32":
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        # Without argtypes, ctypes cannot pass the 64-bit handle value.
        get_info = kernel32.K32GetProcessMemoryInfo
        get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        get_info.restype = wintypes.BOOL
        ok = get_info(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        return int(counters.WorkingSetSize), int(counters.PeakWorkingSetSize)

    if sys.platform == "linux":
        fields = {}
        for line in Path("/proc/self/status").read_text().splitlines():
            key, _, value = line.partition(":")
            fields[key] = value
        # Both are in kilobytes; VmHWM is the peak ("high water mark").
        return int(fields["VmRSS"].split()[0]) * 1024, int(fields["VmHWM"].split()[0]) * 1024

    import resource

    # macOS reports bytes.
    return None, int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def drawn_screens() -> list[bytes]:
    """Four 1920x1080 screens as PNG bytes: code, text page, chat, and blank."""
    screens = []
    for kind in ("code", "page", "chat", "blank"):
        image = Image.new("RGB", (1920, 1080), (30, 30, 30) if kind == "code" else "white")
        draw = ImageDraw.Draw(image)
        if kind == "code":
            for i in range(34):
                draw.text(
                    (20, 20 + i * 30),
                    f"{i + 1:>3}    result = classify(images[{i}])",
                    fill=(212, 212, 170),
                )
        elif kind == "page":
            draw.rectangle((0, 0, 1920, 70), fill=(36, 41, 47))
            for i in range(30):
                draw.text(
                    (300, 110 + i * 30),
                    "The config file lists each category and its prompts." * 2,
                    fill="black",
                )
        elif kind == "chat":
            for i in range(14):
                x = 900 if i % 2 else 300
                draw.rounded_rectangle(
                    (x, 40 + i * 72, x + 700, 96 + i * 72), 18, fill=(225, 235, 250)
                )
                draw.text(
                    (x + 20, 58 + i * 72), "Can you check the build on the ai branch?", fill="black"
                )
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        screens.append(buffer.getvalue())
    return screens


def folder_images(folder: Path) -> list[bytes]:
    paths = sorted(p for p in folder.rglob("*") if p.suffix.lower() in IMAGE_SUFFIXES)
    if not paths:
        raise SystemExit(f"no images found in {folder}")
    return [p.read_bytes() for p in paths]


def run_child(patches: int, runs: int, threads: int | None, images_dir: str | None) -> Measurement:
    from screen_classifier import DEFAULT_CONFIG, ScreenClassifier

    config = replace(DEFAULT_CONFIG, max_num_patches=patches, torch_threads=threads)
    images = folder_images(Path(images_dir)) if images_dir else drawn_screens()
    classifier = ScreenClassifier(config)

    start = time.perf_counter()
    classifier.warmup()
    load_s = time.perf_counter() - start
    for data in images[:3]:  # let torch settle before timing
        classifier.classify(data)

    times = []
    for i in range(runs):
        start = time.perf_counter()
        classifier.classify(images[i % len(images)])
        times.append(time.perf_counter() - start)
    p50, p95, mean = summarize(times)
    now, peak = memory_bytes()
    after_mb = None if now is None else now / 2**20
    return Measurement(patches, runs, load_s, p50, p95, mean, peak / 2**20, after_mb)


def markdown_table(results: Sequence[Measurement]) -> str:
    lines = [
        "| max_num_patches | runs | load (s) | p50 (ms) | p95 (ms) | mean (ms) "
        "| peak RAM (MB) | RAM after runs (MB) |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        lines.append(
            f"| {r.max_num_patches} | {r.runs} | {r.load_s:.1f} | {r.p50_ms:.0f} | "
            f"{r.p95_ms:.0f} | {r.mean_ms:.0f} | {r.peak_rss_mb:.0f} | "
            f"{'n/a' if r.rss_after_mb is None else f'{r.rss_after_mb:.0f}'} |"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--patches", type=int, nargs="+", default=list(DEFAULT_PATCHES))
    parser.add_argument("--runs", type=int, default=50, help="timed calls per setting")
    parser.add_argument("--threads", type=int, help="torch threads (default: torch's choice)")
    parser.add_argument("--images", help="folder of real screenshots (default: drawn screens)")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.child:
        result = run_child(args.patches[0], args.runs, args.threads, args.images)
        print(json.dumps(asdict(result)))
        return 0

    results = []
    for patches in args.patches:
        command = [sys.executable, __file__, "--child", "--patches", str(patches)]
        command += ["--runs", str(args.runs)]
        if args.threads:
            command += ["--threads", str(args.threads)]
        if args.images:
            command += ["--images", args.images]
        print(f"measuring max_num_patches={patches} ...", file=sys.stderr)
        done = subprocess.run(command, capture_output=True, text=True, check=True)
        results.append(Measurement(**json.loads(done.stdout.strip().splitlines()[-1])))

    import torch

    print(f"CPU: {platform.processor()} ({os.cpu_count()} logical cores)")
    print(f"torch threads: {args.threads or torch.get_num_threads()}")
    print(f"Images: {args.images or 'drawn 1920x1080 screens'}\n")
    print(markdown_table(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
