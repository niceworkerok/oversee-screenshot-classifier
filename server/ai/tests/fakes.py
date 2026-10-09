"""Test doubles. They live in tests/, so they never ship in the package."""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence

import numpy as np
from PIL import Image

from screen_classifier.backends import Probabilities


class FakeBackend:
    """A Backend that returns the same fixed probabilities for every image.

    It records how often it was loaded and called, so tests can check lazy
    loading and batching without the real model. delay (seconds) makes load
    and predict_proba slow, so thread tests can catch calls that overlap;
    max_active is the most predict_proba calls that ran at the same time.
    """

    model_id = "fake/model"

    def __init__(self, probabilities: Sequence[float], delay: float = 0.0) -> None:
        row = np.asarray(probabilities, dtype=np.float64)
        if row.ndim != 1 or row.size < 2:
            raise ValueError("probabilities must be a flat list of at least 2 numbers")
        if np.any(row < 0) or not np.isclose(row.sum(), 1.0):
            raise ValueError(f"probabilities must be 0 or more and sum to 1, got {row.tolist()}")
        self.row = row
        self.delay = delay
        self.load_calls = 0
        self.predict_calls: list[int] = []  # number of images in each call
        self.max_active = 0
        self._active = 0
        self._counter_lock = threading.Lock()

    def load(self) -> None:
        time.sleep(self.delay)
        self.load_calls += 1

    def predict_proba(self, images: list[Image.Image]) -> Probabilities:
        if self.load_calls == 0:
            raise RuntimeError("predict_proba was called before load")
        with self._counter_lock:
            self._active += 1
            self.max_active = max(self.max_active, self._active)
        try:
            time.sleep(self.delay)
            self.predict_calls.append(len(images))
            return np.tile(self.row, (len(images), 1))
        finally:
            with self._counter_lock:
                self._active -= 1
