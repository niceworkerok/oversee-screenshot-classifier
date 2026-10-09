"""Test doubles. They live in tests/, so they never ship in the package."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from PIL import Image

from screen_classifier.backends import Probabilities


class FakeBackend:
    """A Backend that returns the same fixed probabilities for every image.

    It records how often it was loaded and called, so tests can check lazy
    loading and batching without the real model.
    """

    model_id = "fake/model"

    def __init__(self, probabilities: Sequence[float]) -> None:
        row = np.asarray(probabilities, dtype=np.float64)
        if row.ndim != 1 or row.size < 2:
            raise ValueError("probabilities must be a flat list of at least 2 numbers")
        if np.any(row < 0) or not np.isclose(row.sum(), 1.0):
            raise ValueError(f"probabilities must be 0 or more and sum to 1, got {row.tolist()}")
        self.row = row
        self.load_calls = 0
        self.predict_calls: list[int] = []  # number of images in each call

    def load(self) -> None:
        self.load_calls += 1

    def predict_proba(self, images: list[Image.Image]) -> Probabilities:
        if self.load_calls == 0:
            raise RuntimeError("predict_proba was called before load")
        self.predict_calls.append(len(images))
        return np.tile(self.row, (len(images), 1))
