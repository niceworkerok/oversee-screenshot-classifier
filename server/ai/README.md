# screen-classifier

Scores one screenshot across a fixed list of content categories (`code`, `doc`, `chat`, `email`,
`web`, `other`) and returns scores that sum to 1. Runs on CPU only, offline after the first model
download. The spec is in [`specs/screenshot-classifier/`](specs/screenshot-classifier/spec.md).

Status: under construction. The Django integration guide is added in task T-16.

## Development setup

Python 3.10 or newer.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate

# CPU-only torch. On Linux the default PyPI wheel includes CUDA and is much larger.
pip install torch --index-url https://download.pytorch.org/whl/cpu

pip install -e .[dev]
pytest
```

`pytest` skips the slow tests, which load the real model. Run them with `pytest -m slow`. The
first run downloads the model (about 1.5 GB) into the Hugging Face cache.

Lint and type checks:

```bash
ruff check .
ruff format --check .
mypy
```
