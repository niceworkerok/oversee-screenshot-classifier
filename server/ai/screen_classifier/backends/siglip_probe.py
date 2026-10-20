"""v2 backend: the SigLIP 2 image encoder with a trained linear probe.

See specs/screenshot-classifier/design.md sections 2.2 and 4.7. The probe is a
small file trained by eval/train_probe.py; it replaces the prompts, so this
backend never encodes text.
"""

from __future__ import annotations

import gc
import zipfile
from importlib import resources
from typing import Any

import numpy as np
import torch
from PIL import Image

from screen_classifier.backends.base import Probabilities
from screen_classifier.backends.siglip_zero_shot import encode_images, load_model
from screen_classifier.config import ClassifierConfig
from screen_classifier.errors import ConfigError

PACKAGED_PROBE = "probe.npz"


class SiglipProbeBackend:
    def __init__(self, config: ClassifierConfig) -> None:
        self.config = config
        self.model_id = config.model_id
        self._model: Any = None
        self._processor: Any = None
        self._weights: torch.Tensor | None = None  # [C, D]
        self._bias: torch.Tensor | None = None  # [C]

    def load(self) -> None:
        # The file first: a missing or mismatched probe fails in a moment,
        # not after the slow model load.
        weights, bias = read_probe(self.config)
        self._weights, self._bias = torch.from_numpy(weights), torch.from_numpy(bias)
        self._model, self._processor = load_model(self.config)
        # This backend never encodes text, so the text encoder goes at once
        # (design §4.7; the same memory saving as v1, task T-13a).
        self._model.text_model = None
        gc.collect()

    def predict_proba(self, images: list[Image.Image]) -> Probabilities:
        if self._weights is None or self._bias is None:
            raise RuntimeError("predict_proba was called before load")
        if not images:
            return np.zeros((0, len(self.config.categories)), dtype=np.float32)

        vectors = encode_images(self._model, self._processor, images, self.config.max_num_patches)
        with torch.inference_mode():
            probs = probe_probabilities(vectors, self._weights, self._bias, self.config.temperature)
        result: Probabilities = probs.numpy()
        return result


def probe_probabilities(
    image_vectors: torch.Tensor, weights: torch.Tensor, bias: torch.Tensor, temperature: float
) -> torch.Tensor:
    """softmax((W @ img + b) / T) for each unit image vector (design §2.2)."""
    logits = image_vectors @ weights.T + bias
    return torch.softmax(logits / temperature, dim=-1)


def read_probe(config: ClassifierConfig) -> tuple[np.ndarray, np.ndarray]:
    """The probe's weights [C, D] and bias [C], checked against config (spec FR-10).

    Raises ConfigError when the file is missing or broken, or was trained with
    other categories, another model or revision, or another max_num_patches.
    """
    where = config.probe_path or f"the packaged {PACKAGED_PROBE}"
    try:
        if config.probe_path:
            source: Any = open(config.probe_path, "rb")  # closed by the with below
        else:
            source = resources.files("screen_classifier").joinpath(PACKAGED_PROBE).open("rb")
        with source, np.load(source, allow_pickle=False) as data:
            weights = np.asarray(data["weights"], dtype=np.float32)
            bias = np.asarray(data["bias"], dtype=np.float32)
            trained = {
                "categories": [str(c) for c in data["categories"]],
                "model_id": str(data["model_id"]),
                "revision": str(data["revision"]),
                "max_num_patches": int(data["max_num_patches"]),
            }
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
        raise ConfigError(f"cannot read the probe file {where}: {e}") from e

    expected = {
        "categories": list(config.categories),
        "model_id": config.model_id,
        "revision": config.revision or "",
        "max_num_patches": config.max_num_patches,
    }
    for key, wanted in expected.items():
        if trained[key] != wanted:
            raise ConfigError(
                f"the probe file {where} was trained with {key} {trained[key]!r}, but the config "
                f"has {wanted!r}; retrain it with eval/train_probe.py"
            )
    n = len(config.categories)
    if weights.ndim != 2 or weights.shape[0] != n or bias.shape != (n,):
        raise ConfigError(
            f"the probe file {where} has weights {weights.shape} and bias {bias.shape}; "
            f"expected ({n}, D) and ({n},)"
        )
    return weights, bias
