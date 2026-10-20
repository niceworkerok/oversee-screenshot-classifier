"""Tests for eval/train_probe.py. They use made-up vectors, so no model is loaded."""

import json
from pathlib import Path
from typing import Any

import numpy as np

from screen_classifier.config import DEFAULT_CONFIG
from tests.eval_scripts import load_eval_script

train_probe = load_eval_script("train_probe")


def unit(rows: list[list[float]]) -> np.ndarray:
    array = np.array(rows, dtype=np.float64)
    result: np.ndarray = array / np.linalg.norm(array, axis=1, keepdims=True)
    return result


# --- near copies ---------------------------------------------------------------


def test_near_copies_share_a_group_and_others_do_not() -> None:
    vectors = unit([[1, 0, 0], [1, 0.01, 0], [0, 1, 0], [0, 0, 1]])
    groups = train_probe.near_copy_groups(vectors, 0.95)
    assert groups[0] == groups[1]
    assert len({int(groups[0]), int(groups[2]), int(groups[3])}) == 3


def test_a_chain_of_near_copies_is_one_group() -> None:
    # a~b and b~c, though a and c are further apart than the threshold.
    vectors = unit([[1, 0], [1, 0.3], [1, 0.6]])
    assert np.dot(vectors[0], vectors[2]) < 0.95 <= np.dot(vectors[0], vectors[1])
    assert len(set(train_probe.near_copy_groups(vectors, 0.95).tolist())) == 1


# --- grouped cross-validation ----------------------------------------------------


def test_each_row_is_scored_by_a_layer_that_never_saw_its_group(monkeypatch: Any) -> None:
    rng = np.random.default_rng(0)
    vectors = unit(rng.normal(size=(30, 8)).tolist())
    labels = np.array([i % 3 for i in range(30)])
    groups = np.array([i // 3 for i in range(30)])  # ten groups of three
    trained_on: list[set[int]] = []
    real_fit = train_probe.fit

    def spy(train_vectors: np.ndarray, train_labels: np.ndarray, strength: float) -> Any:
        rows = {int(np.argmax(np.all(vectors == v, axis=1))) for v in train_vectors}
        trained_on.append({int(groups[r]) for r in rows})
        return real_fit(train_vectors, train_labels, strength)

    monkeypatch.setattr(train_probe, "fit", spy)
    scores = train_probe.cross_validated(vectors, labels, groups, 1.0, 3)

    assert scores.shape == (30, 3)
    assert len(trained_on) == 5
    # Every group is left out of exactly one layer: the one that scores it.
    for group in range(10):
        assert sum(group not in seen for seen in trained_on) == 1


def test_a_category_missing_from_a_fold_gets_a_zero_column() -> None:
    vectors = unit([[1, 0, 0], [1, 0.1, 0], [0, 1, 0], [0, 1, 0.1], [0, 0, 1], [0.1, 0, 1]])
    labels = np.array([0, 0, 1, 1, 2, 2])
    # Each category is one group, so the fold that tests it never trained on it.
    groups = np.array([0, 0, 1, 1, 2, 2])
    scores = train_probe.cross_validated(vectors, labels, groups, 1.0, 3)
    for category in range(3):
        assert (scores[labels == category, category] == 0).all()
    np.testing.assert_allclose(scores.sum(axis=1), 1.0)


# --- the file ----------------------------------------------------------------------


def test_the_file_holds_the_layer_and_what_it_was_trained_with(tmp_path: Path) -> None:
    vectors = unit([[1, 0, 0], [1, 0.1, 0], [0, 1, 0], [0, 1, 0.1], [0, 0, 1], [0.1, 0, 1]])
    labels = np.array([0, 0, 1, 1, 2, 2])
    model = train_probe.fit(vectors, labels, 1.0)
    out = tmp_path / "probe.npz"
    counts = {"code": 2, "doc": 2, "other": 2}

    train_probe.save_probe(out, model, ["code", "doc", "other"], DEFAULT_CONFIG, counts)

    with np.load(out, allow_pickle=False) as probe:
        assert probe["weights"].shape == (3, 3)
        assert probe["weights"].dtype == np.float32
        assert probe["bias"].shape == (3,)
        assert probe["categories"].tolist() == ["code", "doc", "other"]
        assert str(probe["model_id"]) == DEFAULT_CONFIG.model_id
        assert str(probe["revision"]) == DEFAULT_CONFIG.revision
        assert int(probe["max_num_patches"]) == DEFAULT_CONFIG.max_num_patches
        assert json.loads(str(probe["trained_on"]))["images"] == counts
        # The layer gives the same scores as the model it was saved from.
        logits = vectors @ probe["weights"].T + probe["bias"]
        mine = np.exp(logits) / np.exp(logits).sum(axis=1, keepdims=True)
    np.testing.assert_allclose(mine, model.predict_proba(vectors), atol=1e-5)
