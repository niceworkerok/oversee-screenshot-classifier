"""Errors raised by the classifier.

Every error is a ScreenClassifierError, so a caller can catch the whole family
in one place. See specs/screenshot-classifier/design.md section 7.
"""


class ScreenClassifierError(Exception):
    """Base class for every error this package raises on purpose."""


class InvalidImageError(ScreenClassifierError):
    """The input is not an image that can be classified (empty, broken, or too large)."""


class ConfigError(ScreenClassifierError):
    """The configuration is missing a required value or has a value that is not allowed."""
