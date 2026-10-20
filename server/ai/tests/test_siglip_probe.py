"""Tests for the SigLIP probe backend (v2, design §4.7, spec FR-10).

The fast tests use hand-made probe files and a stand-in model. The tests marked
"slow" load the real model with the probe.npz shipped in the package.
"""

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import torch
from PIL import Image

from screen_classifier import ScreenClassifier
from screen_classifier.backends import Backend, siglip_probe
from screen_classifier.backends.siglip_probe import (
    SiglipProbeBackend,
    probe_probabilities,
    read_probe,
)
from screen_classifier.backends.siglip_zero_shot import SiglipZeroShotBackend
from screen_classifier.config import DEFAULT_CONFIG, ClassifierConfig, config_from_dict
from screen_classifier.errors import ConfigError
from tests.test_siglip_zero_shot import blank_screen, code_editor_screen

TWO = {"code": ["a screenshot of code"], "other": ["a blank screen"]}


def write_probe(path: Path, **changes: Any) -> Path:
    """A probe file in the format eval/train_probe.py writes, for config(path)."""
    fields: dict[str, Any] = {
        "weights": np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32),
        "bias": np.array([0.0, 0.5], dtype=np.float32),
        "categories": np.array(["code", "other"]),
        "model_id": np.array(DEFAULT_CONFIG.model_id),
        "revision": np.array(DEFAULT_CONFIG.revision),
        "max_num_patches": np.array(DEFAULT_CONFIG.max_num_patches),
        "trained_on": np.array(json.dumps({"date": "2026-10-19", "images": {}})),
    }
    fields.update(changes)
    fields = {key: value for key, value in fields.items() if value is not None}
    with path.open("wb") as f:
        np.savez(f, **fields)
    return path


def config(path: Path, **changes: Any) -> ClassifierConfig:
    return ClassifierConfig(backend="siglip_probe", categories=TWO, probe_path=str(path), **changes)


# --- math, no model ---------------------------------------------------------------


def test_probabilities_sum_to_one_and_follow_weights_and_bias() -> None:
    weights = torch.tensor([[1.0, 0.0], [0.0, 1.0]])
    bias = torch.tensor([0.0, 0.5])
    images = torch.tensor([[1.0, 0.0], [0.0, 1.0], [0.6, 0.8]])
    probs = probe_probabilities(images, weights, bias, temperature=1.0)
    assert torch.allclose(probs.sum(dim=-1), torch.ones(3))
    # The bias tips the third image, which leans to code by 0.2, over to other.
    assert probs.argmax(dim=-1).tolist() == [0, 1, 1]
    expected = torch.softmax(torch.tensor([0.6, 1.3]), dim=-1)
    assert torch.allclose(probs[2], expected)


def test_higher_temperature_gives_softer_scores() -> None:
    weights, bias = torch.eye(2), torch.zeros(2)
    image = torch.tensor([[1.0, 0.0]])
    sharp = probe_probabilities(image, weights, bias, temperature=0.5)
    soft = probe_probabilities(image, weights, bias, temperature=4.0)
    assert sharp[0, 0] > soft[0, 0] > 0.5


# --- the file ------------------------------------------------------------------------


def test_reads_a_matching_file(tmp_path: Path) -> None:
    weights, bias = read_probe(config(write_probe(tmp_path / "p.npz")))
    assert weights.shape == (2, 2) and weights.dtype == np.float32
    assert bias.tolist() == [0.0, 0.5]


def test_the_packaged_file_matches_the_default_config() -> None:
    default = ClassifierConfig(backend="siglip_probe")
    weights, bias = read_probe(default)
    assert weights.shape == (len(DEFAULT_CONFIG.categories), 768)
    assert bias.shape == (len(DEFAULT_CONFIG.categories),)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read the probe file"):
        read_probe(config(tmp_path / "absent.npz"))


def test_broken_file(tmp_path: Path) -> None:
    broken = tmp_path / "broken.npz"
    broken.write_bytes(b"not a numpy archive")
    with pytest.raises(ConfigError, match="cannot read the probe file"):
        read_probe(config(broken))


def test_file_without_a_field(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read the probe file"):
        read_probe(config(write_probe(tmp_path / "p.npz", bias=None)))


@pytest.mark.parametrize(
    ("key", "file_value"),
    [
        ("categories", np.array(["other", "code"])),  # same names, other order
        ("model_id", np.array("google/siglip2-so400m-patch16-naflex")),
        ("revision", np.array("main")),
        ("max_num_patches", np.array(256)),
    ],
)
def test_each_mismatch_is_refused(tmp_path: Path, key: str, file_value: np.ndarray) -> None:
    path = write_probe(tmp_path / "p.npz", **{key: file_value})
    with pytest.raises(ConfigError, match=f"was trained with {key}"):
        read_probe(config(path))


def test_wrong_shape_is_refused(tmp_path: Path) -> None:
    path = write_probe(tmp_path / "p.npz", weights=np.ones((3, 2), dtype=np.float32))
    with pytest.raises(ConfigError, match="expected"):
        read_probe(config(path))


def test_empty_probe_path_is_refused() -> None:
    with pytest.raises(ConfigError, match="probe_path"):
        config_from_dict({"probe_path": " "})


# --- the backend, with a stand-in model ---------------------------------------------


class StandInModel:
    text_model: object = "text encoder"


def test_load_frees_the_text_encoder_and_scores_with_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = StandInModel()
    vectors = torch.tensor([[1.0, 0.0], [0.6, 0.8]])
    monkeypatch.setattr(siglip_probe, "load_model", lambda cfg: (model, "processor"))
    monkeypatch.setattr(siglip_probe, "encode_images", lambda *args: vectors)

    backend = SiglipProbeBackend(config(write_probe(tmp_path / "p.npz"), temperature=2.0))
    backend.load()
    probs = backend.predict_proba([Image.new("RGB", (8, 8))] * 2)

    assert model.text_model is None
    logits = vectors @ torch.eye(2) + torch.tensor([0.0, 0.5])
    assert np.allclose(probs, torch.softmax(logits / 2.0, dim=-1).numpy())


def test_a_bad_file_fails_before_the_model_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def must_not_load(cfg: ClassifierConfig) -> Any:
        raise AssertionError("the model was loaded before the file was checked")

    monkeypatch.setattr(siglip_probe, "load_model", must_not_load)
    with pytest.raises(ConfigError):
        SiglipProbeBackend(config(tmp_path / "absent.npz")).load()


def test_refuses_to_predict_before_load(tmp_path: Path) -> None:
    backend = SiglipProbeBackend(config(tmp_path / "p.npz"))
    with pytest.raises(RuntimeError, match="before load"):
        backend.predict_proba([Image.new("RGB", (8, 8))])


def test_classifier_picks_the_probe_backend_by_name(tmp_path: Path) -> None:
    classifier = ScreenClassifier(config(tmp_path / "p.npz"))
    backend: Backend = classifier._backend
    assert isinstance(backend, SiglipProbeBackend)


# --- real model, packaged file -------------------------------------------------------


@pytest.mark.slow
def test_scores_drawn_screens_with_the_packaged_probe() -> None:
    backend = SiglipProbeBackend(ClassifierConfig(backend="siglip_probe"))
    backend.load()
    probs = backend.predict_proba([code_editor_screen(), blank_screen()])

    assert probs.shape == (2, len(DEFAULT_CONFIG.categories))
    assert np.all(probs >= 0)
    assert np.allclose(probs.sum(axis=1), 1.0, atol=1e-5)
    assert backend._model.text_model is None
    # NFR-7: deterministic.
    assert np.array_equal(probs, backend.predict_proba([code_editor_screen(), blank_screen()]))


@pytest.mark.slow
def test_scores_equal_the_vectors_training_used() -> None:
    # train_probe.py learns from SiglipZeroShotBackend.image_vectors; scoring
    # must see the same vectors, or the layer would be applied to other numbers.
    images = [code_editor_screen(), blank_screen()]
    trainer_side = SiglipZeroShotBackend(DEFAULT_CONFIG)
    trainer_side.load()
    vectors = trainer_side.image_vectors(images)

    probe = ClassifierConfig(backend="siglip_probe")
    weights, bias = (torch.from_numpy(a) for a in read_probe(probe))
    expected = torch.softmax(vectors @ weights.T + bias, dim=-1).numpy()

    backend = SiglipProbeBackend(probe)
    backend.load()
    assert np.allclose(backend.predict_proba(images), expected, atol=1e-5)
