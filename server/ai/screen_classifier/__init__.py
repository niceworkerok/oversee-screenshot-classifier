"""Screenshot content classifier.

The public API (classify, classify_batch, warmup) is added in later tasks; see
specs/screenshot-classifier/design.md section 4.6.
"""

from screen_classifier.config import (
    DEFAULT_CONFIG,
    ClassifierConfig,
    config_from_dict,
    load_config,
)
from screen_classifier.errors import ConfigError, InvalidImageError, ScreenClassifierError

__version__ = "0.1.0.dev0"

__all__ = [
    "DEFAULT_CONFIG",
    "ClassifierConfig",
    "ConfigError",
    "InvalidImageError",
    "ScreenClassifierError",
    "config_from_dict",
    "load_config",
]
