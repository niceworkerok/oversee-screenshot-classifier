"""Command line tool for quick manual tests (spec FR-8).

    python -m screen_classifier shot.png               print the scores as JSON
    python -m screen_classifier shot.png --config cfg.yaml
    python -m screen_classifier --download             fetch the model ahead of time

The JSON goes to stdout and everything else to stderr, so the output can be
piped into another tool. Exit codes: 0 done, 1 error, 2 bad arguments.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence

from screen_classifier import CONFIG_ENV_VAR
from screen_classifier.classifier import ScreenClassifier
from screen_classifier.config import DEFAULT_CONFIG, load_config
from screen_classifier.errors import ScreenClassifierError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m screen_classifier",
        description="Score a screenshot across content categories and print the JSON.",
    )
    parser.add_argument("image", nargs="?", help="screenshot file (PNG, JPEG, WEBP, or BMP)")
    parser.add_argument(
        "--config",
        help=f"YAML or JSON config file (default: ${CONFIG_ENV_VAR}, or the built-in defaults)",
    )
    parser.add_argument(
        "--download",
        action="store_true",
        help="download the model into the Hugging Face cache if needed, and check it loads",
    )
    args = parser.parse_args(argv)
    if args.image is None and not args.download:
        parser.error("give an image file, --download, or both")

    try:
        path = args.config or os.environ.get(CONFIG_ENV_VAR)
        classifier = ScreenClassifier(load_config(path) if path else DEFAULT_CONFIG)
        if args.download:
            # Loading downloads any missing files, then proves they work.
            classifier.warmup()
            print(f"model ready: {classifier.config.model_id}", file=sys.stderr)
        if args.image is not None:
            result = classifier.classify(args.image)
            print(json.dumps(result, indent=2))
    except (ScreenClassifierError, OSError) as e:
        # OSError covers a missing or unreadable image file.
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
