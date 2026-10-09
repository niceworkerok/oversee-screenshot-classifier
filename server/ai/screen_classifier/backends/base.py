"""The interface every scoring backend follows.

See specs/screenshot-classifier/design.md section 4.3. ScreenClassifier only
talks to this interface, so the model behind it can change without changing
the public API (spec FR-9).
"""

from __future__ import annotations

from typing import Any, Protocol

import numpy as np
from numpy.typing import NDArray
from PIL import Image

# Shape [N, C]: one row per image, one column per category in config order.
# Each row sums to 1.
Probabilities = NDArray[np.floating[Any]]


class Backend(Protocol):
    model_id: str

    def load(self) -> None:
        """Load the model. Called once, before the first predict_proba."""
        ...

    def predict_proba(self, images: list[Image.Image]) -> Probabilities:
        """Score RGB images. Returns shape [len(images), number of categories]."""
        ...
