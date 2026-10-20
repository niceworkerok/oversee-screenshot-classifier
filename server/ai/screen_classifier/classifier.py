"""ScreenClassifier: owns the backend, the locks, and the result format.

See specs/screenshot-classifier/design.md section 4.5 and spec section 6.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator, Sequence
from itertools import islice
from typing import TypedDict

import numpy as np
from PIL import Image

from screen_classifier.backends.base import Backend, Probabilities
from screen_classifier.config import DEFAULT_CONFIG, ClassifierConfig
from screen_classifier.errors import ConfigError
from screen_classifier.image_io import ImageSource, load_image

DECIMALS = 4


class ClassificationResult(TypedDict):
    scores: dict[str, float]
    top: str


class ScreenClassifier:
    def __init__(self, config: ClassifierConfig | None = None, backend: Backend | None = None):
        """Create a classifier. The model is not loaded until it is first needed.

        backend replaces the one named in config; tests use it to pass a fake.
        """
        self.config = config or DEFAULT_CONFIG
        self.categories = list(self.config.categories)
        self._backend = backend or _make_backend(self.config)
        self._loaded = False
        self._load_lock = threading.Lock()
        # torch already uses every core for one call, so calls in parallel
        # threads would only fight over the CPU (design §4.5).
        self._predict_lock = threading.Lock()

    def warmup(self) -> None:
        """Load the model and score one small image, so the first real call is not slow."""
        self._predict([Image.new("RGB", (64, 64), "white")])

    def classify(self, image: ImageSource) -> ClassificationResult:
        return format_result(self.categories, self._predict([load_image(image)])[0])

    def classify_batch(
        self, images: Iterable[ImageSource], batch_size: int = 8
    ) -> list[ClassificationResult]:
        """Classify many images, batch_size at a time.

        Images are decoded one batch at a time, so a long list never sits in
        memory all at once. A bad image raises InvalidImageError for the whole
        call.
        """
        if batch_size < 1:
            raise ValueError(f"batch_size must be at least 1, got {batch_size}")
        results: list[ClassificationResult] = []
        for chunk in _chunks(images, batch_size):
            probs = self._predict([load_image(src) for src in chunk])
            results.extend(format_result(self.categories, row) for row in probs)
        return results

    def _predict(self, images: list[Image.Image]) -> Probabilities:
        self._ensure_loaded()
        with self._predict_lock:
            probs = self._backend.predict_proba(images)
        expected = (len(images), len(self.categories))
        if probs.shape != expected:
            raise RuntimeError(
                f"backend {self._backend.model_id} returned shape {probs.shape}, "
                f"expected {expected}"
            )
        return probs

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._load_lock:
            # Another thread may have loaded it while this one waited.
            if not self._loaded:
                self._backend.load()
                self._loaded = True


def format_result(categories: Sequence[str], row: Probabilities) -> ClassificationResult:
    """Round to DECIMALS places, keeping the sum at exactly 1 (spec section 6).

    Rounding can leave the sum a little off 1. The difference goes to the top
    score, where it changes the meaning the least.
    """
    top_index = int(np.argmax(row))
    rounded = [round(float(p), DECIMALS) for p in row]
    rounded[top_index] = round(rounded[top_index] + 1.0 - sum(rounded), DECIMALS)
    return {"scores": dict(zip(categories, rounded, strict=True)), "top": categories[top_index]}


def _make_backend(config: ClassifierConfig) -> Backend:
    if config.backend == "siglip_zero_shot":
        # Imported here, because it imports torch, which takes a few seconds.
        from screen_classifier.backends.siglip_zero_shot import SiglipZeroShotBackend

        return SiglipZeroShotBackend(config)
    if config.backend == "siglip_probe":
        from screen_classifier.backends.siglip_probe import SiglipProbeBackend

        return SiglipProbeBackend(config)
    raise ConfigError(
        f"unknown backend {config.backend!r}; known: 'siglip_zero_shot', 'siglip_probe'"
    )


def _chunks(items: Iterable[ImageSource], size: int) -> Iterator[list[ImageSource]]:
    iterator = iter(items)
    while chunk := list(islice(iterator, size)):
        yield chunk
