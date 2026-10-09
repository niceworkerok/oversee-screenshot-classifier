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


def test_peak_memory_is_measured() -> None:
    before = benchmark.peak_rss_bytes()
    block = bytearray(200 * 2**20)  # hold 200 MB
    block[::4096] = b"x" * len(block[::4096])  # touch every page so it is really in RAM
    after = benchmark.peak_rss_bytes()
    assert before > 10 * 2**20
    assert after - before > 150 * 2**20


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
    row = benchmark.Measurement(576, 50, 12.34, 501.2, 812.9, 530.0, 1650.4)
    lines = benchmark.markdown_table([row]).splitlines()
    assert lines[0].startswith("| max_num_patches |")
    assert lines[2] == "| 576 | 50 | 12.3 | 501 | 813 | 530 | 1650 |"
