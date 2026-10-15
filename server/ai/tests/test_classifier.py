import io
import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np
import pytest
from PIL import Image

from screen_classifier import ConfigError, InvalidImageError
from screen_classifier.classifier import ScreenClassifier, format_result
from screen_classifier.config import DEFAULT_CONFIG, config_from_dict
from tests.fakes import FakeBackend

CATEGORIES = list(DEFAULT_CONFIG.categories)  # code, doc, chat, email, web, other
ROW = [0.2, 0.6, 0.05, 0.0, 0.13, 0.02]


def png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 24), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def make(row: list[float] = ROW, delay: float = 0.0) -> tuple[ScreenClassifier, FakeBackend]:
    backend = FakeBackend(row, delay=delay)
    return ScreenClassifier(DEFAULT_CONFIG, backend=backend), backend


# --- result format (spec section 6) -----------------------------------------


def test_classify_returns_scores_and_top() -> None:
    classifier, _ = make()
    result = classifier.classify(png())
    assert result == {
        "scores": {"code": 0.2, "doc": 0.6, "chat": 0.05, "email": 0.0, "web": 0.13, "other": 0.02},
        "top": "doc",
    }


def test_result_is_plain_json() -> None:
    classifier, _ = make()
    result = classifier.classify(png())
    assert json.loads(json.dumps(result)) == result
    assert all(type(score) is float for score in result["scores"].values())


def test_scores_are_in_config_order() -> None:
    classifier, _ = make()
    assert list(classifier.classify(png())["scores"]) == CATEGORIES


def test_rounding_keeps_the_sum_at_one() -> None:
    # Each third rounds down to 0.3333, so the sum would be 0.9999; the
    # missing 0.0001 goes to the top score.
    third = 1 / 3
    result = format_result(["a", "b", "c"], np.array([third, third, third]))
    assert result["scores"] == {"a": 0.3334, "b": 0.3333, "c": 0.3333}
    assert result["top"] == "a"


@pytest.mark.parametrize("seed", range(20))
def test_random_rows_round_to_four_places_and_sum_to_one(seed: int) -> None:
    rng = np.random.default_rng(seed)
    row = rng.dirichlet(np.ones(6) * 0.5)
    result = format_result(CATEGORIES, row)
    scores = list(result["scores"].values())
    assert sum(scores) == pytest.approx(1.0, abs=1e-9)
    assert all(0.0 <= s <= 1.0 for s in scores)
    assert all(round(s, 4) == s for s in scores)
    assert result["top"] == CATEGORIES[int(np.argmax(row))]
    assert result["scores"][result["top"]] == max(scores)


def test_a_tie_picks_the_first_category_in_config_order() -> None:
    result = format_result(["a", "b", "c"], np.array([0.4, 0.4, 0.2]))
    assert result["top"] == "a"


# --- loading (FR-3) ---------------------------------------------------------


def test_creating_does_not_load_the_model() -> None:
    _, backend = make()
    assert backend.load_calls == 0


def test_first_call_loads_once() -> None:
    classifier, backend = make()
    classifier.classify(png())
    classifier.classify(png())
    assert backend.load_calls == 1


def test_warmup_loads_and_runs_one_image() -> None:
    classifier, backend = make()
    classifier.warmup()
    assert backend.load_calls == 1
    assert backend.predict_calls == [1]
    classifier.classify(png())
    assert backend.load_calls == 1


def test_failed_load_is_tried_again_on_the_next_call() -> None:
    class FailsOnce(FakeBackend):
        def load(self) -> None:
            if self.load_calls == 0 and not getattr(self, "failed", False):
                self.failed = True
                raise OSError("disk not ready")
            super().load()

    backend = FailsOnce(ROW)
    classifier = ScreenClassifier(DEFAULT_CONFIG, backend=backend)
    with pytest.raises(OSError, match="disk not ready"):
        classifier.classify(png())
    assert classifier.classify(png())["top"] == "doc"
    assert backend.load_calls == 1


def test_unknown_backend_name() -> None:
    with pytest.raises(ConfigError, match="unknown backend 'nope'"):
        ScreenClassifier(config_from_dict({"backend": "nope"}))


def test_default_backend_is_siglip_and_not_loaded() -> None:
    classifier = ScreenClassifier()
    assert classifier._backend.model_id == DEFAULT_CONFIG.model_id
    assert classifier._loaded is False


# --- batches (FR-2) ---------------------------------------------------------


def test_classify_batch_splits_into_batches() -> None:
    classifier, backend = make()
    results = classifier.classify_batch([png()] * 19, batch_size=8)
    assert len(results) == 19
    assert backend.predict_calls == [8, 8, 3]
    assert all(r["top"] == "doc" for r in results)


def test_classify_batch_accepts_a_generator() -> None:
    classifier, backend = make()

    def images() -> Iterator[bytes]:
        for _ in range(3):
            yield png()

    assert len(classifier.classify_batch(images(), batch_size=2)) == 3
    assert backend.predict_calls == [2, 1]


def test_classify_batch_of_nothing() -> None:
    classifier, backend = make()
    assert classifier.classify_batch([]) == []
    assert backend.load_calls == 0


@pytest.mark.parametrize("batch_size", [0, -1])
def test_bad_batch_size(batch_size: int) -> None:
    classifier, _ = make()
    with pytest.raises(ValueError, match="batch_size"):
        classifier.classify_batch([png()], batch_size=batch_size)


def test_bad_image_in_a_batch_raises() -> None:
    classifier, _ = make()
    with pytest.raises(InvalidImageError):
        classifier.classify_batch([png(), b"not an image"])


def test_bad_image_is_rejected_before_scoring() -> None:
    classifier, backend = make()
    with pytest.raises(InvalidImageError):
        classifier.classify(b"")
    assert backend.predict_calls == []


# --- backend contract -------------------------------------------------------


def test_backend_with_the_wrong_number_of_categories() -> None:
    classifier, _ = make(row=[0.5, 0.5])
    with pytest.raises(RuntimeError, match="shape"):
        classifier.classify(png())


# --- threads (FR-7) ---------------------------------------------------------


def test_ten_threads_at_once() -> None:
    classifier, backend = make(delay=0.02)
    start = threading.Barrier(10)

    def call(_: Any) -> dict[str, Any]:
        start.wait()  # all ten threads call at the same moment
        return dict(classifier.classify(png()))

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(call, range(10)))

    assert backend.load_calls == 1
    assert backend.max_active == 1  # scoring calls never overlapped
    assert len(backend.predict_calls) == 10
    assert all(r == results[0] for r in results)
