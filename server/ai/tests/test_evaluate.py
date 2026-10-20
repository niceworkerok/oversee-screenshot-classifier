"""Tests for eval/evaluate.py. The fast tests use a fake classify function; the
slow test runs the real model on drawn screens."""

import math
from collections.abc import Callable
from pathlib import Path

import pytest
from PIL import Image

from screen_classifier import InvalidImageError
from tests.eval_scripts import load_eval_script
from tests.test_siglip_zero_shot import blank_screen, code_editor_screen

evaluate = load_eval_script("evaluate")

CATS = ["code", "doc", "other"]


def make_data(root: Path, files: dict[str, list[str]]) -> Path:
    for category, names in files.items():
        (root / category).mkdir(parents=True, exist_ok=True)
        for name in names:
            Image.new("RGB", (8, 8)).save(root / category / name)
    return root


def fake_classify(table: dict[str, list[float]]) -> Callable[[Path], dict[str, object]]:
    """Returns the scores listed for each file name, in CATS order."""

    def classify(path: Path) -> dict[str, object]:
        if path.name not in table:
            raise InvalidImageError(f"cannot read the image: {path.name}")
        row = table[path.name]
        return {"scores": dict(zip(CATS, row, strict=True)), "top": CATS[row.index(max(row))]}

    return classify


# --- finding the images -----------------------------------------------------


def test_samples_are_labeled_by_folder(tmp_path: Path) -> None:
    make_data(tmp_path, {"code": ["a.png", "b.png"], "other": ["c.png"]})
    (tmp_path / "code" / "notes.txt").write_text("not an image", encoding="utf-8")
    (tmp_path / "doc").mkdir()  # an empty category is fine
    samples = evaluate.load_samples(tmp_path, CATS)
    assert [(s.path.name, s.label) for s in samples] == [
        ("a.png", "code"),
        ("b.png", "code"),
        ("c.png", "other"),
    ]


def test_images_in_subfolders_keep_the_category(tmp_path: Path) -> None:
    (tmp_path / "doc" / "dark-theme").mkdir(parents=True)
    Image.new("RGB", (8, 8)).save(tmp_path / "doc" / "dark-theme" / "x.jpg", format="JPEG")
    assert [s.label for s in evaluate.load_samples(tmp_path, CATS)] == ["doc"]


def test_folder_that_is_not_a_category(tmp_path: Path) -> None:
    make_data(tmp_path, {"code": ["a.png"], "news": ["b.png"]})
    with pytest.raises(SystemExit, match="not categories: news"):
        evaluate.load_samples(tmp_path, CATS)


def test_missing_data_folder(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="T-02"):
        evaluate.load_samples(tmp_path / "missing", CATS)


def test_folder_without_images(tmp_path: Path) -> None:
    (tmp_path / "code").mkdir()
    with pytest.raises(SystemExit, match="no images"):
        evaluate.load_samples(tmp_path, CATS)


# --- the report -------------------------------------------------------------

SCORES = {
    "c1.png": [0.8, 0.1, 0.1],  # code, right
    "c2.png": [0.3, 0.6, 0.1],  # code, wrong: predicted doc
    "d1.png": [0.2, 0.7, 0.1],  # doc, right
    "o1.png": [0.0, 0.1, 0.9],  # other, right
}


@pytest.fixture
def report_text(tmp_path: Path) -> str:
    make_data(
        tmp_path,
        {"code": ["c1.png", "c2.png", "broken.png"], "doc": ["d1.png"], "other": ["o1.png"]},
    )
    samples = evaluate.load_samples(tmp_path, CATS)
    report = evaluate.evaluate(samples, fake_classify(SCORES), CATS)
    text: str = evaluate.markdown(report, tmp_path)
    return text


def test_accuracy_and_target(report_text: str) -> None:
    assert "4 classified, 1 skipped" in report_text
    assert "**Top-1 accuracy: 75.0%** (3 of 4). This meets the AC-1 target of 75%." in report_text


def test_mean_true_score_and_log_loss(report_text: str) -> None:
    true_scores = [0.8, 0.3, 0.7, 0.9]
    assert f"Mean score of the true category: {sum(true_scores) / 4:.3f}" in report_text
    expected = -sum(math.log(p) for p in true_scores) / 4
    assert f"Log-loss: {expected:.3f}" in report_text


def test_per_category_rows(report_text: str) -> None:
    assert "| code | 2 | 1.00 | 0.50 | 0.67 |" in report_text
    assert "| doc | 1 | 0.50 | 1.00 | 0.67 |" in report_text
    assert "| other | 1 | 1.00 | 1.00 | 1.00 |" in report_text


def test_confusion_matrix(report_text: str) -> None:
    assert "| true \\ predicted | code | doc | other |" in report_text
    assert "| code | 1 | 1 | 0 |" in report_text
    assert "| doc | 0 | 1 | 0 |" in report_text
    assert "| other | 0 | 0 | 1 |" in report_text


def test_wrong_and_skipped_files_are_listed(report_text: str) -> None:
    assert "### Wrong predictions (1)" in report_text
    assert "| code/c2.png | code | doc | 0.600 | 0.300 |" in report_text
    assert "### Skipped (1)" in report_text
    assert "| broken.png | cannot read the image: broken.png |" in report_text


def test_log_loss_uses_config_order_not_alphabetical() -> None:
    # "other" before "code": sklearn.metrics.log_loss would read the columns
    # in alphabetical order and score the wrong category.
    cats = ["other", "code"]
    report = evaluate.Report(
        cats, labels=["other"], predictions=["other"], scores=[[0.9, 0.1]], paths=[Path("x.png")]
    )
    assert f"Log-loss: {-math.log(0.9):.3f}" in evaluate.markdown(report, Path())


def test_log_loss_of_a_zero_score_is_clipped_not_infinite() -> None:
    import numpy as np

    assert evaluate.log_loss(np.array([0.0])) == pytest.approx(-math.log(1e-15))


def test_below_target_says_misses(tmp_path: Path) -> None:
    make_data(tmp_path, {"code": ["c2.png"]})
    report = evaluate.evaluate(evaluate.load_samples(tmp_path, CATS), fake_classify(SCORES), CATS)
    assert "This misses the AC-1 target" in evaluate.markdown(report, tmp_path)


def test_nothing_classified(tmp_path: Path) -> None:
    make_data(tmp_path, {"code": ["broken.png"]})
    report = evaluate.evaluate(evaluate.load_samples(tmp_path, CATS), fake_classify({}), CATS)
    text = evaluate.markdown(report, tmp_path)
    assert text.startswith("No image could be classified.")
    assert "broken.png" in text


# --- real model -------------------------------------------------------------


@pytest.mark.slow
def test_runs_on_a_data_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "code").mkdir()
    (tmp_path / "other").mkdir()
    code_editor_screen().save(tmp_path / "code" / "editor.png")
    blank_screen().save(tmp_path / "other" / "blank.png")
    assert evaluate.main(["--data", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    # Runs end to end with the default backend. Not a check of accuracy: the
    # probe (the default since T-23) learned from real screenshots, and reads
    # this drawn editor, with no window around it, as chat (eval/RESULTS.md).
    assert "Images: 2 classified, 0 skipped." in out
    assert "**Top-1 accuracy:" in out
    assert "### Confusion matrix" in out
