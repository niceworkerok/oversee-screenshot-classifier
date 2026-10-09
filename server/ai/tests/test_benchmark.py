"""Fast checks for the helpers in eval/benchmark.py. The benchmark itself is
run by hand; its numbers go in eval/RESULTS.md."""

import importlib.util
import io
import sys
from pathlib import Path
from types import ModuleType

import pytest
from PIL import Image


def load_benchmark() -> ModuleType:
    path = Path(__file__).parents[1] / "eval" / "benchmark.py"
    spec = importlib.util.spec_from_file_location("benchmark", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses looks the module up here while the file runs.
    sys.modules["benchmark"] = module
    spec.loader.exec_module(module)
    return module


benchmark = load_benchmark()


def test_summarize_gives_milliseconds() -> None:
    times = [i / 1000 for i in range(1, 101)]  # 1 ms to 100 ms
    p50, p95, mean = benchmark.summarize(times)
    assert p50 == pytest.approx(50.5)
    assert p95 == pytest.approx(95.05)
    assert mean == pytest.approx(50.5)


def test_memory_is_measured() -> None:
    now_before, peak_before = benchmark.memory_bytes()
    block = bytearray(200 * 2**20)  # hold 200 MB
    block[::4096] = b"x" * len(block[::4096])  # touch every page so it is really in RAM
    now_during, peak_during = benchmark.memory_bytes()
    del block
    now_after, peak_after = benchmark.memory_bytes()

    assert peak_before > 10 * 2**20
    assert peak_during - peak_before > 150 * 2**20
    assert peak_after == peak_during  # the peak never goes down
    if now_before is not None:  # None on macOS
        assert now_after is not None and now_during is not None
        assert now_during - now_before > 150 * 2**20
        assert now_during - now_after > 150 * 2**20  # freed memory leaves "now"


def test_drawn_screens_are_full_hd_pngs() -> None:
    screens = benchmark.drawn_screens()
    assert len(screens) == 4
    for data in screens:
        image = Image.open(io.BytesIO(data))
        assert (image.format, image.size) == ("PNG", (1920, 1080))


def test_folder_images_reads_supported_files(tmp_path: Path) -> None:
    (tmp_path / "code").mkdir()
    Image.new("RGB", (8, 8)).save(tmp_path / "code" / "a.png")
    Image.new("RGB", (8, 8)).save(tmp_path / "b.JPG", format="JPEG")
    (tmp_path / "notes.txt").write_text("skip me", encoding="utf-8")
    assert len(benchmark.folder_images(tmp_path)) == 2


def test_folder_without_images(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="no images"):
        benchmark.folder_images(tmp_path)


def test_markdown_table() -> None:
    rows = [
        benchmark.Measurement(576, 50, 12.34, 501.2, 812.9, 530.0, 1650.4, 1049.6),
        benchmark.Measurement(256, 50, 8.0, 200.0, 250.0, 210.0, 1600.0, None),
    ]
    lines = benchmark.markdown_table(rows).splitlines()
    assert lines[0].startswith("| max_num_patches |")
    assert lines[2] == "| 576 | 50 | 12.3 | 501 | 813 | 530 | 1650 | 1050 |"
    assert lines[3] == "| 256 | 50 | 8.0 | 200 | 250 | 210 | 1600 | n/a |"
