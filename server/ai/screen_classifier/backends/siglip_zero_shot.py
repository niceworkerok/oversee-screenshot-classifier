"""v1 backend: SigLIP 2 zero-shot scoring.

See specs/screenshot-classifier/design.md sections 2 and 4.4. The prompts are
turned into one vector per category once, in load(). After that, each call
only runs the image encoder.
"""

from __future__ import annotations

import gc
from typing import Any

import numpy as np
import torch
from PIL import Image

from screen_classifier.backends.base import Probabilities
from screen_classifier.config import ClassifierConfig
from screen_classifier.errors import ScreenClassifierError

# SigLIP 2 was trained with text padded to 64 tokens; other lengths score worse.
TEXT_MAX_LENGTH = 64


class SiglipZeroShotBackend:
    def __init__(self, config: ClassifierConfig) -> None:
        self.config = config
        self.model_id = config.model_id
        self._model: Any = None
        self._processor: Any = None
        self._category_vectors: torch.Tensor | None = None  # [C, D], unit length
        self._logit_scale = 0.0

    def load(self) -> None:
        self._model, self._processor = load_model(self.config)

        prompts = [p for ps in self.config.categories.values() for p in ps]
        counts = [len(ps) for ps in self.config.categories.values()]
        text_inputs = self._processor(
            text=prompts, padding="max_length", max_length=TEXT_MAX_LENGTH, return_tensors="pt"
        )
        with torch.inference_mode():
            text_features = _features(self._model.get_text_features(**text_inputs))
        self._category_vectors = category_vectors(text_features, counts)
        self._logit_scale = float(self._model.logit_scale.detach().exp())

        # The text encoder was only needed for the prompts above. It holds 282M
        # of the model's 375M numbers, so freeing it roughly halves the memory
        # (about 2.15 GB to 1.07 GB) and does not change any score (T-13a).
        self._model.text_model = None
        gc.collect()

    def predict_proba(self, images: list[Image.Image]) -> Probabilities:
        if self._category_vectors is None:
            raise RuntimeError("predict_proba was called before load")
        if not images:
            return np.zeros((0, len(self.config.categories)), dtype=np.float32)

        with torch.inference_mode():
            probs = probabilities(
                self.image_vectors(images),
                self._category_vectors,
                self._logit_scale,
                self.config.temperature,
            )
        result: Probabilities = probs.numpy()
        return result

    def image_vectors(self, images: list[Image.Image]) -> torch.Tensor:
        """One unit-length vector per image, [N, D].

        The trained probe learns from these (eval/train_probe.py), so it sees
        exactly what this backend scores.
        """
        if self._model is None:
            raise RuntimeError("image_vectors was called before load")
        return encode_images(self._model, self._processor, images, self.config.max_num_patches)


def load_model(config: ClassifierConfig) -> tuple[Any, Any]:
    """The model (float32, eval mode) and its processor, from the HF cache or the hub.

    Shared by both backends (design §4.4 and §4.7).
    """
    # Imported here, so importing this package stays fast for code that
    # never loads the model (for example the tests that use FakeBackend).
    from transformers import AutoModel, AutoProcessor

    if config.torch_threads is not None:
        # Process-wide: torch has one thread pool per process.
        torch.set_num_threads(config.torch_threads)

    try:
        model = AutoModel.from_pretrained(config.model_id, revision=config.revision)
        # transformers ships this method without type hints.
        processor = AutoProcessor.from_pretrained(  # type: ignore[no-untyped-call]
            config.model_id, revision=config.revision
        )
    except OSError as e:
        # transformers' own message names neither the model nor our
        # download command (design §7).
        raise ScreenClassifierError(
            f"cannot load model {config.model_id!r}: {e}\n"
            "If this machine has no internet (HF_HUB_OFFLINE=1), first run "
            "`python -m screen_classifier --download` with internet access, "
            "using the same HF_HOME, so the model is in the cache."
        ) from e
    return model.float().eval(), processor


def encode_images(
    model: Any, processor: Any, images: list[Image.Image], max_num_patches: int
) -> torch.Tensor:
    """One unit-length image vector per image, [N, D]. Shared by both backends."""
    inputs = processor(images=images, max_num_patches=max_num_patches, return_tensors="pt")
    with torch.inference_mode():
        features = _features(model.get_image_features(**inputs))
    return torch.nn.functional.normalize(features, dim=-1)


def _features(output: Any) -> torch.Tensor:
    """The embedding from get_image_features or get_text_features.

    transformers 4.x returns the tensor itself; 5.x returns a model output
    whose pooler_output holds it.
    """
    if isinstance(output, torch.Tensor):
        return output
    features: torch.Tensor = output.pooler_output
    return features


def category_vectors(text_features: torch.Tensor, counts: list[int]) -> torch.Tensor:
    """Average each category's prompt vectors into one unit vector (design §2, step 1).

    text_features has one row per prompt, grouped by category in config order;
    counts says how many rows belong to each category.
    """
    unit = torch.nn.functional.normalize(text_features, dim=-1)
    means = torch.stack([group.mean(dim=0) for group in torch.split(unit, counts)])
    return torch.nn.functional.normalize(means, dim=-1)


def probabilities(
    image_features: torch.Tensor,
    category_vectors: torch.Tensor,
    logit_scale: float,
    temperature: float,
) -> torch.Tensor:
    """Turn image vectors into category probabilities (design §2, steps 2 to 4).

    SigLIP's logit_bias is the same for every category, and softmax cancels a
    shared offset, so it is left out.
    """
    unit = torch.nn.functional.normalize(image_features, dim=-1)
    logits = logit_scale * unit @ category_vectors.T
    return torch.softmax(logits / temperature, dim=-1)
