"""Accuracy report on the labeled eval set (task T-12; design §8, spec AC-1).

    python eval/evaluate.py                          # eval/data, default config
    python eval/evaluate.py --data path/to/folder --config cfg.yaml

The data folder has one subfolder per category, named like the config keys:
eval/data/code/*.png, eval/data/doc/*.png, and so on. The folder name is the
true label. The report goes to stdout as Markdown; model messages go to stderr.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# scikit-learn ships without type hints.
from sklearn.metrics import (  # type: ignore[import-untyped]
    confusion_matrix,
    precision_recall_fscore_support,
)

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
DEFAULT_DATA = Path(__file__).parent / "data"
TARGET_ACCURACY = 0.75  # spec AC-1, v1 zero-shot

# Takes an image path, returns the classifier result: {"scores": {...}, "top": ...}.
ClassifyFn = Callable[[Path], dict[str, object]]


@dataclass
class Sample:
    path: Path
    label: str


@dataclass
class Report:
    categories: list[str]
    labels: list[str] = field(default_factory=list)
    predictions: list[str] = field(default_factory=list)
    scores: list[list[float]] = field(default_factory=list)  # one row per image, category order
    paths: list[Path] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)  # (file, error)


def load_samples(root: Path, categories: Sequence[str]) -> list[Sample]:
    """Every image under root/<category>/, labeled by its folder."""
    if not root.is_dir():
        raise SystemExit(f"no eval data folder at {root} (see task T-02)")
    unknown = sorted(p.name for p in root.iterdir() if p.is_dir() and p.name not in categories)
    if unknown:
        raise SystemExit(
            f"folders that are not categories: {', '.join(unknown)}; "
            f"categories are: {', '.join(categories)}"
        )
    samples = [
        Sample(path, category)
        for category in categories
        if (root / category).is_dir()
        for path in sorted((root / category).rglob("*"))
        if path.suffix.lower() in IMAGE_SUFFIXES
    ]
    if not samples:
        raise SystemExit(f"no images found under {root}")
    return samples


def evaluate(samples: Sequence[Sample], classify: ClassifyFn, categories: list[str]) -> Report:
    from screen_classifier import InvalidImageError

    report = Report(categories)
    for i, sample in enumerate(samples, start=1):
        print(f"[{i}/{len(samples)}] {sample.path.name}", file=sys.stderr)
        try:
            result = classify(sample.path)
        except InvalidImageError as e:
            # One bad file should not stop a run of 150 images.
            report.skipped.append((sample.path, str(e)))
            continue
        scores = result["scores"]
        assert isinstance(scores, dict)
        report.labels.append(sample.label)
        report.predictions.append(str(result["top"]))
        report.scores.append([float(scores[c]) for c in categories])
        report.paths.append(sample.path)
    return report


def markdown(report: Report, data_root: Path, target: str = "AC-1") -> str:
    """The report as Markdown. target names the acceptance criterion the
    accuracy is judged against: AC-1 for zero-shot, AC-6 for the probe."""
    cats = report.categories
    if not report.labels:
        return "No image could be classified.\n" + _skipped_section(report)

    labels = np.array(report.labels)
    predictions = np.array(report.predictions)
    scores = np.array(report.scores)
    true_index = np.array([cats.index(label) for label in report.labels])
    true_scores = scores[np.arange(len(scores)), true_index]
    accuracy = float((labels == predictions).mean())
    verdict = "meets" if accuracy >= TARGET_ACCURACY else "misses"

    lines = [
        f"Images: {len(labels)} classified, {len(report.skipped)} skipped.",
        "",
        f"**Top-1 accuracy: {accuracy:.1%}** ({int((labels == predictions).sum())} of "
        f"{len(labels)}). This {verdict} the {target} target of {TARGET_ACCURACY:.0%}.",
        "",
        f"Mean score of the true category: {true_scores.mean():.3f}",
        f"Log-loss: {log_loss(true_scores):.3f} (lower is better)",
        "",
        "### Per category",
        "",
        "| category | images | precision | recall | F1 |",
        "|---|---:|---:|---:|---:|",
    ]
    precision, recall, f1, support = precision_recall_fscore_support(
        labels, predictions, labels=cats, zero_division=0
    )
    for i, cat in enumerate(cats):
        lines.append(
            f"| {cat} | {support[i]} | {precision[i]:.2f} | {recall[i]:.2f} | {f1[i]:.2f} |"
        )

    matrix = confusion_matrix(labels, predictions, labels=cats)
    lines += [
        "",
        "### Confusion matrix",
        "",
        "Rows are the true category; columns are the predicted one.",
        "",
        "| true \\ predicted | " + " | ".join(cats) + " |",
        "|---|" + "---:|" * len(cats),
    ]
    for i, cat in enumerate(cats):
        lines.append(f"| {cat} | " + " | ".join(str(n) for n in matrix[i]) + " |")

    wrong = [i for i in range(len(labels)) if labels[i] != predictions[i]]
    lines += ["", f"### Wrong predictions ({len(wrong)})", ""]
    if wrong:
        lines += ["| file | true | predicted | score of predicted | score of true |"]
        lines += ["|---|---|---|---:|---:|"]
        for i in wrong:
            name = report.paths[i].relative_to(data_root).as_posix()
            pred_score = scores[i, cats.index(predictions[i])]
            lines.append(
                f"| {name} | {labels[i]} | {predictions[i]} | {pred_score:.3f} | "
                f"{scores[i, true_index[i]]:.3f} |"
            )
    else:
        lines.append("None.")
    return "\n".join(lines) + "\n" + _skipped_section(report)


def log_loss(true_scores: np.ndarray) -> float:
    """Mean of -log(score of the true category).

    Computed here instead of with sklearn.metrics.log_loss, which assumes the
    score columns are in alphabetical order; ours are in config order. Scores
    are rounded to 4 places, so a true score of 0 is clipped instead of making
    the result infinite.
    """
    return float(-np.log(np.clip(true_scores, 1e-15, 1.0)).mean())


def _skipped_section(report: Report) -> str:
    if not report.skipped:
        return ""
    rows = "\n".join(f"| {path.name} | {error} |" for path, error in report.skipped)
    return f"\n### Skipped ({len(report.skipped)})\n\n| file | error |\n|---|---|\n{rows}\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, help="labeled image folder")
    parser.add_argument("--config", help="YAML or JSON config file (default: built-in)")
    args = parser.parse_args(argv)

    from screen_classifier import CONFIG_ENV_VAR, DEFAULT_CONFIG, ScreenClassifier, load_config

    path = args.config or os.environ.get(CONFIG_ENV_VAR)
    config = load_config(path) if path else DEFAULT_CONFIG
    categories = list(config.categories)
    samples = load_samples(args.data, categories)

    classifier = ScreenClassifier(config)
    report = evaluate(samples, lambda p: dict(classifier.classify(p)), categories)
    print(f"Config: {path or 'built-in defaults'}; model {config.model_id} @ {config.revision}")
    print(f"Data: {args.data}\n")
    if config.backend == "siglip_probe":
        # design §8: on the set it was trained on, the probe looks far better than it is.
        print(
            "**Warning:** backend siglip_probe. If the probe was trained on this folder, this "
            "score is not a fair measure; eval/train_probe.py reports the fair one (spec AC-6). "
            "For zero-shot, pass a --config with `backend: siglip_zero_shot`.\n"
        )
    print(
        markdown(report, args.data, target="AC-6" if config.backend == "siglip_probe" else "AC-1")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
