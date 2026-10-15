"""Tests for the SigLIP zero-shot backend.

The math tests are fast and need no model. The tests marked "slow" load the
real model (about 1.5 GB, downloaded once into the Hugging Face cache) and are
skipped by default; run them with `pytest -m slow`.
"""

from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
import torch
from PIL import Image, ImageDraw, ImageFont

from screen_classifier.backends import Backend
from screen_classifier.backends.siglip_zero_shot import (
    TEXT_MAX_LENGTH,
    SiglipZeroShotBackend,
    category_vectors,
    probabilities,
)
from screen_classifier.config import DEFAULT_CONFIG, ClassifierConfig

# --- math, no model ---------------------------------------------------------


def test_category_vectors_average_each_group_and_have_unit_length() -> None:
    text_features = torch.tensor(
        [
            [2.0, 0.0],  # category A, prompt 1
            [0.0, 3.0],  # category A, prompt 2
            [0.0, -5.0],  # category B, only prompt
        ]
    )
    vectors = category_vectors(text_features, [2, 1])
    # Each prompt counts the same, whatever its length: A is halfway between
    # (1, 0) and (0, 1).
    half = 2**-0.5
    assert torch.allclose(vectors, torch.tensor([[half, half], [0.0, -1.0]]))


def test_probabilities_sum_to_one_and_pick_the_closest_category() -> None:
    cats = torch.eye(3)  # three categories on the three axes
    images = torch.tensor([[0.0, 4.0, 1.0], [1.0, 0.0, 0.0]])
    probs = probabilities(images, cats, logit_scale=10.0, temperature=1.0)
    assert probs.shape == (2, 3)
    assert torch.allclose(probs.sum(dim=-1), torch.ones(2))
    assert probs.argmax(dim=-1).tolist() == [1, 0]


def test_probabilities_ignore_image_vector_length() -> None:
    cats = torch.eye(2)
    short = probabilities(torch.tensor([[1.0, 2.0]]), cats, 10.0, 1.0)
    long = probabilities(torch.tensor([[10.0, 20.0]]), cats, 10.0, 1.0)
    assert torch.allclose(short, long)


def test_higher_temperature_gives_softer_scores() -> None:
    cats = torch.eye(2)
    image = torch.tensor([[1.0, 0.5]])
    sharp = probabilities(image, cats, 10.0, temperature=0.5)
    soft = probabilities(image, cats, 10.0, temperature=4.0)
    assert sharp[0, 0] > soft[0, 0] > 0.5


def test_backend_follows_the_backend_interface() -> None:
    # Creating the backend does not load the model.
    backend: Backend = SiglipZeroShotBackend(DEFAULT_CONFIG)
    assert backend.model_id == DEFAULT_CONFIG.model_id


def test_refuses_to_predict_before_load() -> None:
    with pytest.raises(RuntimeError, match="before load"):
        SiglipZeroShotBackend(DEFAULT_CONFIG).predict_proba([Image.new("RGB", (8, 8))])


# --- real model -------------------------------------------------------------

CODE_LINES = [
    "def load_config(path: str | Path) -> ClassifierConfig:",
    '    """Read a config from a .yaml, .yml, or .json file."""',
    "    path = Path(path)",
    "    suffix = path.suffix.lower()",
    '    if suffix not in (".yaml", ".yml", ".json"):',
    '        raise ConfigError(f"bad config file: {path}")',
    "    try:",
    '        text = path.read_text(encoding="utf-8")',
    "    except OSError as e:",
    '        raise ConfigError(f"cannot read {path}: {e}") from e',
    "    for key, value in data.items():",
    "        if key not in known:",
    "            unknown.append(key)",
    "    return ClassifierConfig(**data)",
]

MONOSPACE_FONTS = [
    "C:/Windows/Fonts/consola.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/System/Library/Fonts/Menlo.ttc",
]


def monospace_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in MONOSPACE_FONTS:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def code_editor_screen() -> Image.Image:
    """A dark editor with line numbers and code, drawn in memory (no real screenshot)."""
    image = Image.new("RGB", (1920, 1080), (30, 30, 30))
    draw = ImageDraw.Draw(image)
    font = monospace_font(26)
    draw.rectangle((0, 0, 1920, 40), fill=(50, 50, 50))  # tab bar
    for i in range(32):
        line = CODE_LINES[i % len(CODE_LINES)]
        y = 60 + i * 31
        draw.text((20, y), f"{i + 1:>3}", font=font, fill=(110, 110, 110))
        draw.text((110, y), line, font=font, fill=(212, 212, 170))
    return image


def blank_screen() -> Image.Image:
    return Image.new("RGB", (1920, 1080), (0, 90, 160))


@pytest.fixture(scope="module")
def backend() -> Iterator[SiglipZeroShotBackend]:
    loaded = SiglipZeroShotBackend(DEFAULT_CONFIG)
    loaded.load()
    yield loaded


@pytest.mark.slow
def test_scores_drawn_screens(backend: SiglipZeroShotBackend) -> None:
    probs = backend.predict_proba([code_editor_screen(), blank_screen()])
    names = list(DEFAULT_CONFIG.categories)

    assert probs.shape == (2, len(names))
    assert np.all(probs >= 0)
    assert np.allclose(probs.sum(axis=1), 1.0, atol=1e-5)
    assert names[int(probs[0].argmax())] == "code"
    assert names[int(probs[1].argmax())] == "other"


@pytest.mark.slow
def test_matches_the_full_models_own_scoring() -> None:
    # With one prompt per category, our scores must equal a softmax over the
    # logits that a full, untouched copy of the model computes. This proves we
    # read the right embedding and scale, and that freeing the text encoder
    # after load (T-13a) changes nothing.
    from transformers import AutoModel, AutoProcessor

    one_prompt = {key: prompts[:1] for key, prompts in DEFAULT_CONFIG.categories.items()}
    ours = SiglipZeroShotBackend(ClassifierConfig(categories=one_prompt))
    ours.load()
    images = [code_editor_screen(), blank_screen()]

    model_id, revision = DEFAULT_CONFIG.model_id, DEFAULT_CONFIG.revision
    full = AutoModel.from_pretrained(model_id, revision=revision).float().eval()
    processor = AutoProcessor.from_pretrained(model_id, revision=revision)  # type: ignore[no-untyped-call]
    inputs = processor(
        text=[p[0] for p in one_prompt.values()],
        images=images,
        padding="max_length",
        max_length=TEXT_MAX_LENGTH,
        max_num_patches=DEFAULT_CONFIG.max_num_patches,
        return_tensors="pt",
    )
    with torch.inference_mode():
        expected = torch.softmax(full(**inputs).logits_per_image, dim=-1).numpy()
    assert np.allclose(ours.predict_proba(images), expected, atol=1e-4)


@pytest.mark.slow
def test_text_encoder_is_freed_after_load(backend: SiglipZeroShotBackend) -> None:
    model = backend._model
    assert model.text_model is None
    params = sum(p.numel() for p in model.parameters())
    assert params < 100_000_000  # the image encoder alone is about 93M


@pytest.mark.slow
def test_same_image_gives_the_same_scores(backend: SiglipZeroShotBackend) -> None:
    # NFR-7: deterministic.
    first = backend.predict_proba([code_editor_screen()])
    second = backend.predict_proba([code_editor_screen()])
    assert np.array_equal(first, second)


@pytest.mark.slow
def test_batch_gives_the_same_scores_as_one_by_one(backend: SiglipZeroShotBackend) -> None:
    one_by_one = np.vstack(
        [backend.predict_proba([code_editor_screen()]), backend.predict_proba([blank_screen()])]
    )
    batch = backend.predict_proba([code_editor_screen(), blank_screen()])
    assert np.allclose(one_by_one, batch, atol=1e-4)


@pytest.mark.slow
def test_empty_list_gives_zero_rows(backend: SiglipZeroShotBackend) -> None:
    assert backend.predict_proba([]).shape == (0, len(DEFAULT_CONFIG.categories))
