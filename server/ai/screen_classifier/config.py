"""Classifier settings and the YAML/JSON config loader.

See specs/screenshot-classifier/design.md section 4.1.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from screen_classifier.errors import ConfigError

# Catches screens that fit no other category, so the other scores are not forced up (spec §4).
REQUIRED_CATEGORY = "other"

DEFAULT_MODEL_ID = "google/siglip2-base-patch16-naflex"
# The Hugging Face commit of DEFAULT_MODEL_ID that was tested (eval/RESULTS.md).
# Pinned, so a change on Hugging Face cannot quietly change our scores (NFR-7).
PINNED_REVISION = "b53b807d3a2d5e2b3911292f2d69e5341cdc064c"


@cache
def _default_categories_cached() -> dict[str, list[str]]:
    text = (
        resources.files("screen_classifier")
        .joinpath("default_config.yaml")
        .read_text(encoding="utf-8")
    )
    data = yaml.safe_load(text)
    categories: dict[str, list[str]] = data["categories"]
    return categories


def _default_categories() -> dict[str, list[str]]:
    # A copy, so one config can never change the defaults of another.
    return {key: list(prompts) for key, prompts in _default_categories_cached().items()}


@dataclass(frozen=True)
class ClassifierConfig:
    model_id: str = DEFAULT_MODEL_ID
    # The trained probe, while it beats zero-shot by at least 10 points on the
    # eval set (spec AC-6 as amended 2026-10-19; eval/RESULTS.md).
    backend: str = "siglip_probe"
    # Category key -> prompts. The key order is the order of the output scores.
    categories: dict[str, list[str]] = field(default_factory=_default_categories)
    # NaFlex resolution budget: 256 is fast, 1024 is sharper.
    max_num_patches: int = 576
    temperature: float = 1.0
    # None keeps the torch default.
    torch_threads: int | None = None
    # A Hugging Face commit hash, branch, or tag. None means PINNED_REVISION
    # for DEFAULT_MODEL_ID, and the latest version for any other model.
    # Use "main" to follow the latest version of the default model on purpose.
    revision: str | None = None
    # The trained layer for backend "siglip_probe" (design §2.2). None means the
    # probe.npz shipped in this package.
    probe_path: str | None = None

    def __post_init__(self) -> None:
        _check_non_empty_str("model_id", self.model_id)
        _check_non_empty_str("backend", self.backend)
        # frozen=True blocks normal assignment; store copies so later changes to
        # the caller's dict or lists cannot reach this config.
        object.__setattr__(self, "categories", _checked_categories(self.categories))
        _check_positive_int("max_num_patches", self.max_num_patches)
        object.__setattr__(self, "temperature", _checked_temperature(self.temperature))
        if self.torch_threads is not None:
            _check_positive_int("torch_threads", self.torch_threads)
        if self.probe_path is not None:
            _check_non_empty_str("probe_path", self.probe_path)
        if self.revision is not None:
            _check_non_empty_str("revision", self.revision)
        elif self.model_id == DEFAULT_MODEL_ID:
            # Only for the default model: another model does not have this
            # commit, and loading it would fail with "revision not found".
            object.__setattr__(self, "revision", PINNED_REVISION)


def config_from_dict(data: Mapping[str, Any]) -> ClassifierConfig:
    """Build a config from a dict. Keys left out use the defaults."""
    known = {f.name for f in fields(ClassifierConfig)}
    unknown = sorted(str(key) for key in data if key not in known)
    if unknown:
        # A typo such as "temprature" would otherwise be ignored without a word.
        raise ConfigError(f"unknown config keys: {', '.join(unknown)}")
    return ClassifierConfig(**data)


def load_config(path: str | Path) -> ClassifierConfig:
    """Read a config from a .yaml, .yml, or .json file."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in (".yaml", ".yml", ".json"):
        raise ConfigError(f"config file must end in .yaml, .yml, or .json: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read config file {path}: {e}") from e
    try:
        data = json.loads(text) if suffix == ".json" else yaml.safe_load(text)
    except (json.JSONDecodeError, yaml.YAMLError) as e:
        raise ConfigError(f"cannot parse config file {path}: {e}") from e
    if not isinstance(data, Mapping):
        raise ConfigError(f"{path}: the top level must be a mapping of settings")
    try:
        return config_from_dict(data)
    except ConfigError as e:
        raise ConfigError(f"{path}: {e}") from e


def _check_non_empty_str(name: str, value: object) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} must be a non-empty string, got {value!r}")


def _check_positive_int(name: str, value: object) -> None:
    # bool is a subclass of int, so `true` in YAML would otherwise pass as 1.
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"{name} must be a whole number above 0, got {value!r}")


def _checked_temperature(value: object) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ConfigError(f"temperature must be a number above 0, got {value!r}")
    return float(value)


def _checked_categories(value: object) -> dict[str, list[str]]:
    if not isinstance(value, Mapping):
        raise ConfigError("categories must be a mapping of category name to a list of prompts")
    if len(value) < 2:
        raise ConfigError(f"categories needs at least 2 entries, got {len(value)}")
    if REQUIRED_CATEGORY not in value:
        raise ConfigError(f"categories must include {REQUIRED_CATEGORY!r}")

    checked: dict[str, list[str]] = {}
    for key, prompts in value.items():
        if not isinstance(key, str) or not key.strip():
            raise ConfigError(f"category names must be non-empty strings, got {key!r}")
        # A plain string is iterable, so check for a list first; otherwise
        # `code: "a screenshot"` would become one prompt per letter.
        if not isinstance(prompts, (list, tuple)) or not prompts:
            raise ConfigError(f"category {key!r} needs a list with at least 1 prompt")
        for prompt in prompts:
            if not isinstance(prompt, str) or not prompt.strip():
                raise ConfigError(
                    f"category {key!r} has a prompt that is not a non-empty string: {prompt!r}"
                )
        checked[key] = list(prompts)
    return checked


DEFAULT_CONFIG = ClassifierConfig()
