"""Collect screenshots for the labeled eval set (task T-02).

    python eval/collect.py                    # every 30 s into eval/inbox/
    python eval/collect.py --every 20 --limit 300

Saves one PNG per display at each tick, while you work normally, until you
press Ctrl+C or --limit pictures are saved. A display that has not changed
since its last picture is skipped, so an idle screen does not fill the inbox.

Afterwards, move each file from eval/inbox/ into eval/data/<category>/ by
hand; that folder name is the true label evaluate.py reads. The inbox is kept
apart from eval/data because evaluate.py refuses folders that are not
categories. Both folders are in .gitignore: these are real screens.

Windows only, like the agent whose screenshots the classifier reads.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import hashlib
import sys
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageGrab

DEFAULT_INBOX = Path(__file__).parent / "inbox"

Rect = tuple[int, int, int, int]  # left, top, right, bottom


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.DWORD),
        ("rcMonitor", ctypes.wintypes.RECT),
        ("rcWork", ctypes.wintypes.RECT),
        ("dwFlags", ctypes.wintypes.DWORD),
    ]


def display_rects() -> list[Rect]:
    """Each display's bounds in physical pixels, primary display first."""
    user32 = ctypes.windll.user32
    found: list[tuple[bool, Rect]] = []

    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_int,
        ctypes.wintypes.HMONITOR,
        ctypes.wintypes.HDC,
        ctypes.POINTER(ctypes.wintypes.RECT),
        ctypes.wintypes.LPARAM,
    )

    def on_monitor(monitor: int, _dc: int, _rect: object, _data: int) -> int:
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        user32.GetMonitorInfoW(monitor, ctypes.byref(info))
        r = info.rcMonitor
        primary = bool(info.dwFlags & 1)  # MONITORINFOF_PRIMARY
        found.append((primary, (r.left, r.top, r.right, r.bottom)))
        return 1

    # Kept in a variable so it is not garbage-collected while Windows calls it.
    callback = callback_type(on_monitor)
    user32.EnumDisplayMonitors(None, None, callback, 0)
    found.sort(key=lambda item: not item[0])
    return [rect for _, rect in found]


def grab_displays() -> list[Image.Image]:
    """One picture per display, cut from a single grab of the whole desktop."""
    rects = display_rects()
    desktop = ImageGrab.grab(all_screens=True)
    # The grab starts at the virtual desktop's top-left, which is negative when
    # a display sits left of or above the primary one.
    origin_x = min(rect[0] for rect in rects)
    origin_y = min(rect[1] for rect in rects)
    return [
        desktop.crop((left - origin_x, top - origin_y, right - origin_x, bottom - origin_y))
        for left, top, right, bottom in rects
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_INBOX, help="folder to save into")
    parser.add_argument("--every", type=float, default=30.0, help="seconds between ticks")
    parser.add_argument("--limit", type=int, default=0, help="stop after this many (0: never)")
    args = parser.parse_args(argv)

    if sys.platform != "win32":
        raise SystemExit("collect.py captures Windows displays only")
    if args.every <= 0:
        raise SystemExit("--every must be above 0")

    # Physical pixels, so the display bounds match the grab on a scaled display.
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    args.out.mkdir(parents=True, exist_ok=True)

    last: dict[int, str] = {}
    saved = 0
    print(f"Saving into {args.out} every {args.every:g} s. Ctrl+C to stop.", file=sys.stderr)
    try:
        while True:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            for index, image in enumerate(grab_displays()):
                digest = hashlib.sha256(image.tobytes()).hexdigest()
                if last.get(index) == digest:
                    continue
                last[index] = digest
                image.save(args.out / f"{stamp}-d{index}.png")
                saved += 1
                if args.limit and saved >= args.limit:
                    print(f"Saved {saved}; limit reached.", file=sys.stderr)
                    return 0
            print(f"{stamp}: {saved} saved", file=sys.stderr)
            time.sleep(args.every)
    except KeyboardInterrupt:
        print(f"\nStopped. Saved {saved} into {args.out}.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
