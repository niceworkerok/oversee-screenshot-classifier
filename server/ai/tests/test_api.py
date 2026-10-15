import subprocess
import sys
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from PIL import Image

import screen_classifier
from screen_classifier import DEFAULT_CONFIG, ConfigError, ScreenClassifier
from tests.fakes import FakeBackend

ROW = [0.2, 0.6, 0.05, 0.0, 0.13, 0.02]


@pytest.fixture(autouse=True)
def fresh_default(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test starts with no shared classifier and no config variable."""
    monkeypatch.setattr(screen_classifier, "_default", None)
    monkeypatch.delenv(screen_classifier.CONFIG_ENV_VAR, raising=False)
    yield


def use_fake() -> FakeBackend:
    backend = FakeBackend(ROW)
    screen_classifier._default = ScreenClassifier(DEFAULT_CONFIG, backend=backend)
    return backend


def test_import_in_a_fresh_python_does_not_load_torch() -> None:
    # The T-09 done check, plus: importing stays fast, because torch only
    # loads with the model.
    code = (
        "import sys\n"
        "from screen_classifier import classify, classify_batch, warmup\n"
        "print('torch' in sys.modules, 'transformers' in sys.modules)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert out.split() == ["False", "False"]


def test_classify_uses_the_shared_classifier() -> None:
    backend = use_fake()
    result = screen_classifier.classify(Image.new("RGB", (8, 8)))
    assert result["top"] == "doc"
    assert backend.predict_calls == [1]


def test_classify_batch_passes_batch_size() -> None:
    backend = use_fake()
    results = screen_classifier.classify_batch([Image.new("RGB", (8, 8))] * 5, batch_size=2)
    assert len(results) == 5
    assert backend.predict_calls == [2, 2, 1]


def test_warmup_loads_the_shared_classifier() -> None:
    backend = use_fake()
    screen_classifier.warmup()
    assert backend.load_calls == 1


def test_without_the_variable_the_defaults_are_used() -> None:
    assert screen_classifier._default_classifier().config == DEFAULT_CONFIG


def test_empty_variable_means_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(screen_classifier.CONFIG_ENV_VAR, "")
    assert screen_classifier._default_classifier().config == DEFAULT_CONFIG


def test_config_file_from_the_variable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("temperature: 0.5\nmax_num_patches: 256\n", encoding="utf-8")
    monkeypatch.setenv(screen_classifier.CONFIG_ENV_VAR, str(path))
    config = screen_classifier._default_classifier().config
    assert config.temperature == 0.5
    assert config.max_num_patches == 256


def test_bad_config_file_raises_and_is_tried_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("temperature: 0\n", encoding="utf-8")
    monkeypatch.setenv(screen_classifier.CONFIG_ENV_VAR, str(path))
    with pytest.raises(ConfigError, match="temperature"):
        screen_classifier._default_classifier()

    path.write_text("temperature: 2\n", encoding="utf-8")
    assert screen_classifier._default_classifier().config.temperature == 2.0


def test_the_same_classifier_is_reused() -> None:
    assert screen_classifier._default_classifier() is screen_classifier._default_classifier()


def test_threads_share_one_classifier() -> None:
    start = threading.Barrier(10)

    def get(_: int) -> ScreenClassifier:
        start.wait()
        return screen_classifier._default_classifier()

    with ThreadPoolExecutor(max_workers=10) as pool:
        created = list(pool.map(get, range(10)))
    assert all(c is created[0] for c in created)
