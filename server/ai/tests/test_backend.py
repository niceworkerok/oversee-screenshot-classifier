import numpy as np
import pytest
from PIL import Image

from screen_classifier.backends import Backend
from tests.fakes import FakeBackend

ROW = [0.1, 0.6, 0.3]


def images(count: int) -> list[Image.Image]:
    return [Image.new("RGB", (8, 8)) for _ in range(count)]


def test_fake_backend_follows_the_backend_interface() -> None:
    # mypy checks this assignment, so a change to Backend that the fake does
    # not follow fails the type check.
    backend: Backend = FakeBackend(ROW)
    assert backend.model_id == "fake/model"


def test_returns_one_row_per_image_in_category_order() -> None:
    backend = FakeBackend(ROW)
    backend.load()
    probs = backend.predict_proba(images(3))
    assert probs.shape == (3, 3)
    assert np.allclose(probs, [ROW, ROW, ROW])
    assert np.allclose(probs.sum(axis=1), 1.0)


def test_empty_list_gives_zero_rows() -> None:
    backend = FakeBackend(ROW)
    backend.load()
    assert backend.predict_proba([]).shape == (0, 3)


def test_records_loads_and_batch_sizes() -> None:
    backend = FakeBackend(ROW)
    backend.load()
    backend.predict_proba(images(2))
    backend.predict_proba(images(5))
    assert backend.load_calls == 1
    assert backend.predict_calls == [2, 5]


def test_refuses_to_predict_before_load() -> None:
    with pytest.raises(RuntimeError, match="before load"):
        FakeBackend(ROW).predict_proba(images(1))


@pytest.mark.parametrize(
    "row",
    [[0.5, 0.4], [1.2, -0.2], [1.0], [[0.5, 0.5]]],
    ids=["does not sum to 1", "negative", "one category", "not flat"],
)
def test_rejects_bad_probabilities(row: list[float]) -> None:
    with pytest.raises(ValueError, match="probabilities"):
        FakeBackend(row)
