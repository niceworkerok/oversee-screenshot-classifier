"""Train the v2 probe on the labeled eval set (task T-21; design §2.2 and §8, spec AC-6).

    python eval/train_probe.py                     # eval/data -> screen_classifier/probe.npz
    python eval/train_probe.py --out probe.npz --config cfg.yaml

Encodes every labeled screenshot once, then measures the probe with 5-fold
grouped cross-validation: each screenshot is scored by a layer trained on the
other folds, and near copies (image vectors at least --threshold alike) are kept
in one fold. That report, on stdout as Markdown, is what AC-6 is judged on.
Last, it trains the layer on every screenshot and writes the file.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import numpy as np
from PIL import Image

# scikit-learn ships without type hints.
from sklearn.linear_model import LogisticRegression  # type: ignore[import-untyped]
from sklearn.model_selection import GroupKFold  # type: ignore[import-untyped]

sys.path.insert(0, str(Path(__file__).parent))
import evaluate  # noqa: E402  (a sibling script, not a package)

from screen_classifier.config import ClassifierConfig  # noqa: E402

DEFAULT_OUT = Path(__file__).parents[1] / "screen_classifier" / "probe.npz"
DEFAULT_THRESHOLD = 0.95  # design §8
STRENGTHS = (0.1, 0.3, 1.0, 3.0, 10.0, 30.0, 100.0)  # scikit-learn's C: higher fits closer
FOLDS = 5
BATCH = 8


def near_copy_groups(vectors: np.ndarray, threshold: float) -> np.ndarray:
    """A group number per row; rows whose cosine similarity reaches threshold
    share a group, and so does anything linked through a chain of them.

    vectors must be unit length, so the dot product is the cosine.
    """
    parent = list(range(len(vectors)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    similar = vectors @ vectors.T
    for i, j in zip(*np.nonzero(np.triu(similar >= threshold, k=1)), strict=True):
        parent[root(int(i))] = root(int(j))
    roots = [root(i) for i in range(len(vectors))]
    numbers = {r: n for n, r in enumerate(dict.fromkeys(roots))}
    return np.array([numbers[r] for r in roots])


def fit(vectors: np.ndarray, labels: np.ndarray, strength: float) -> LogisticRegression:
    # balanced: a category with few screenshots is not outvoted by a large one.
    model = LogisticRegression(C=strength, class_weight="balanced", max_iter=5000)
    return model.fit(vectors, labels)


def cross_validated(
    vectors: np.ndarray, labels: np.ndarray, groups: np.ndarray, strength: float, n_cats: int
) -> np.ndarray:
    """Scores [N, n_cats] for each row from a layer that never saw its group."""
    scores = np.zeros((len(labels), n_cats))
    folds = GroupKFold(n_splits=min(FOLDS, len(set(groups.tolist()))))
    for train, test in folds.split(vectors, labels, groups):
        model = fit(vectors[train], labels[train], strength)
        # A fold may lack a category; its column stays 0 for that fold.
        scores[np.ix_(test, model.classes_)] = model.predict_proba(vectors[test])
    return scores


def save_probe(
    out: Path,
    model: LogisticRegression,
    categories: list[str],
    config: ClassifierConfig,
    counts: dict[str, int],
) -> None:
    """Write the file design §2.2 describes: numbers and names only, no image."""
    out.parent.mkdir(parents=True, exist_ok=True)
    trained_on = {"date": date.today().isoformat(), "images": counts}
    with out.open("wb") as f:
        np.savez(
            f,
            weights=model.coef_.astype(np.float32),
            bias=model.intercept_.astype(np.float32),
            categories=np.array(categories),
            model_id=np.array(config.model_id),
            revision=np.array(config.revision or ""),
            max_num_patches=np.array(config.max_num_patches),
            trained_on=np.array(json.dumps(trained_on)),
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=evaluate.DEFAULT_DATA, help="labeled images")
    parser.add_argument("--config", help="YAML or JSON config file (default: built-in)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="where to write the probe")
    parser.add_argument(
        "--threshold", type=float, default=DEFAULT_THRESHOLD, help="near-copy cosine similarity"
    )
    args = parser.parse_args(argv)

    from screen_classifier import CONFIG_ENV_VAR, DEFAULT_CONFIG, InvalidImageError, load_config
    from screen_classifier.backends.siglip_zero_shot import SiglipZeroShotBackend
    from screen_classifier.image_io import load_image

    path = args.config or os.environ.get(CONFIG_ENV_VAR)
    config = load_config(path) if path else DEFAULT_CONFIG
    categories = list(config.categories)
    samples = evaluate.load_samples(args.data, categories)

    backend = SiglipZeroShotBackend(config)
    backend.load()
    report = evaluate.Report(categories)
    kept: list[evaluate.Sample] = []
    rows: list[np.ndarray] = []
    for start in range(0, len(samples), BATCH):
        images: list[Image.Image] = []
        for number, sample in enumerate(samples[start : start + BATCH], start=start + 1):
            print(f"[{number}/{len(samples)}] {sample.path.name}", file=sys.stderr)
            try:
                images.append(load_image(sample.path))
            except InvalidImageError as e:
                report.skipped.append((sample.path, str(e)))
                continue
            kept.append(sample)
        if images:
            rows.append(backend.image_vectors(images).numpy())

    labels = np.array([categories.index(s.label) for s in kept])
    counts = {c: int((labels == i).sum()) for i, c in enumerate(categories)}
    too_few = [c for c, n in counts.items() if n < 2]
    if too_few:
        raise SystemExit(
            f"every category needs at least 2 images; too few in: {', '.join(too_few)}"
        )
    vectors = np.concatenate(rows)
    groups = near_copy_groups(vectors, args.threshold)

    accuracy = {}
    for strength in STRENGTHS:
        scores = cross_validated(vectors, labels, groups, strength, len(categories))
        accuracy[strength] = float((scores.argmax(axis=1) == labels).mean())
    # The weakest fit among the best scores: less likely to have learned the set by heart.
    best = min(s for s in STRENGTHS if accuracy[s] == max(accuracy.values()))
    scores = cross_validated(vectors, labels, groups, best, len(categories))

    report.labels = [s.label for s in kept]
    report.predictions = [categories[i] for i in scores.argmax(axis=1)]
    report.scores = scores.tolist()
    report.paths = [s.path for s in kept]

    n_groups = len(set(groups.tolist()))
    print(
        f"Probe for model {config.model_id} @ {config.revision}, "
        f"max_num_patches {config.max_num_patches}"
    )
    print(f"Data: {args.data}")
    print(
        f"Near copies (cosine >= {args.threshold}): {len(kept)} images in {n_groups} groups. "
        "Groups at other thresholds: "
        + ", ".join(f"{t}: {len(set(near_copy_groups(vectors, t).tolist()))}" for t in (0.90, 0.98))
    )
    print(
        f"{min(FOLDS, n_groups)}-fold grouped cross-validation accuracy by C: "
        + ", ".join(f"{s:g}: {a:.1%}" for s, a in accuracy.items())
        + f". Chosen C = {best:g}.\n"
    )
    print(evaluate.markdown(report, args.data, target="AC-6"))

    save_probe(args.out, fit(vectors, labels, best), categories, config, counts)
    print(f"Wrote {args.out}, trained on all {len(kept)} images.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
