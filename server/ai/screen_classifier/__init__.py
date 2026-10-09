"""Screenshot content classifier.

    from screen_classifier import classify
    result = classify("shot.png")   # {"scores": {...}, "top": "doc"}

The functions here share one ScreenClassifier per process, created on first
use. It reads its config from the file named in the SCREEN_CLASSIFIER_CONFIG
environment variable, or uses the built-in defaults. See
specs/screenshot-classifier/design.md section 4.6.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterable

from screen_classifier.classifier import ClassificationResult, ScreenClassifier
from screen_classifier.config import (
    DEFAULT_CONFIG,
    ClassifierConfig,
    config_from_dict,
    load_config,
)
from screen_classifier.errors import ConfigError, InvalidImageError, ScreenClassifierError
from screen_classifier.image_io import ImageSource

__version__ = "0.1.0.dev0"

CONFIG_ENV_VAR = "SCREEN_CLASSIFIER_CONFIG"

_default: ScreenClassifier | None = None
_default_lock = threading.Lock()


def classify(image: ImageSource) -> ClassificationResult:
    """Score one screenshot. Loads the model on the first call."""
    return _default_classifier().classify(image)


def classify_batch(
    images: Iterable[ImageSource], batch_size: int = 8
) -> list[ClassificationResult]:
    """Score many screenshots, batch_size at a time."""
    return _default_classifier().classify_batch(images, batch_size=batch_size)


def warmup() -> None:
    """Load the model now, so the first classify() call is not slow."""
    _default_classifier().warmup()


def _default_classifier() -> ScreenClassifier:
    global _default
    if _default is None:
        with _default_lock:
            # Another thread may have created it while this one waited.
            if _default is None:
                path = os.environ.get(CONFIG_ENV_VAR)
                config = load_config(path) if path else DEFAULT_CONFIG
                _default = ScreenClassifier(config)
    return _default


__all__ = [
    "CONFIG_ENV_VAR",
    "DEFAULT_CONFIG",
    "ClassificationResult",
    "ClassifierConfig",
    "ConfigError",
    "ImageSource",
    "InvalidImageError",
    "ScreenClassifier",
    "ScreenClassifierError",
    "classify",
    "classify_batch",
    "config_from_dict",
    "load_config",
    "warmup",
]
