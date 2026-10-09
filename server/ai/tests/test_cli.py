import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image

import screen_classifier.__main__ as cli
from screen_classifier import CONFIG_ENV_VAR, ClassifierConfig, ScreenClassifier
from tests.fakes import FakeBackend

ROW = [0.2, 0.6, 0.05, 0.0, 0.13, 0.02]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[ScreenClassifier]]:
    """Make the CLI use FakeBackend. The list holds each classifier it creates."""
    created: list[ScreenClassifier] = []

    def make(config: ClassifierConfig) -> ScreenClassifier:
        classifier = ScreenClassifier(config, backend=FakeBackend(ROW))
        created.append(classifier)
        return classifier

    monkeypatch.setattr(cli, "ScreenClassifier", make)
    monkeypatch.delenv(CONFIG_ENV_VAR, raising=False)
    yield created


@pytest.fixture
def image_path(tmp_path: Path) -> Path:
    path = tmp_path / "shot.png"
    Image.new("RGB", (32, 24), "white").save(path)
    return path


def backend_of(classifier: ScreenClassifier) -> FakeBackend:
    backend = classifier._backend
    assert isinstance(backend, FakeBackend)
    return backend


def test_prints_the_result_as_json(
    fake: list[ScreenClassifier], image_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([str(image_path)]) == 0
    out = capsys.readouterr().out
    assert json.loads(out) == {
        "scores": {"code": 0.2, "doc": 0.6, "chat": 0.05, "email": 0.0, "web": 0.13, "other": 0.02},
        "top": "doc",
    }


def test_config_option(fake: list[ScreenClassifier], image_path: Path, tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("temperature: 0.5\n", encoding="utf-8")
    assert cli.main([str(image_path), "--config", str(config)]) == 0
    assert fake[0].config.temperature == 0.5


def test_config_from_the_environment_variable(
    fake: list[ScreenClassifier],
    image_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("temperature: 3\n", encoding="utf-8")
    monkeypatch.setenv(CONFIG_ENV_VAR, str(config))
    assert cli.main([str(image_path)]) == 0
    assert fake[0].config.temperature == 3.0


def test_config_option_wins_over_the_variable(
    fake: list[ScreenClassifier],
    image_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from_env = tmp_path / "env.yaml"
    from_env.write_text("temperature: 3\n", encoding="utf-8")
    from_option = tmp_path / "option.yaml"
    from_option.write_text("temperature: 0.5\n", encoding="utf-8")
    monkeypatch.setenv(CONFIG_ENV_VAR, str(from_env))
    assert cli.main([str(image_path), "--config", str(from_option)]) == 0
    assert fake[0].config.temperature == 0.5


def test_download_alone_loads_the_model_and_prints_no_json(
    fake: list[ScreenClassifier], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["--download"]) == 0
    assert backend_of(fake[0]).load_calls == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "model ready" in captured.err


def test_download_and_image_together(
    fake: list[ScreenClassifier], image_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([str(image_path), "--download"]) == 0
    assert json.loads(capsys.readouterr().out)["top"] == "doc"
    assert backend_of(fake[0]).load_calls == 1


def test_missing_image_file(
    fake: list[ScreenClassifier], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main([str(tmp_path / "missing.png")]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error:")


def test_file_that_is_not_an_image(
    fake: list[ScreenClassifier], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "notes.png"
    path.write_text("not an image", encoding="utf-8")
    assert cli.main([str(path)]) == 1
    assert "cannot read the image" in capsys.readouterr().err


def test_bad_config_file(
    fake: list[ScreenClassifier],
    image_path: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text("temperature: 0\n", encoding="utf-8")
    assert cli.main([str(image_path), "--config", str(config)]) == 1
    assert "temperature" in capsys.readouterr().err
    assert fake == []  # stopped before creating a classifier


def test_no_arguments_is_a_usage_error(
    fake: list[ScreenClassifier], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main([])
    assert exit_info.value.code == 2
    assert "give an image file" in capsys.readouterr().err


@pytest.mark.slow
def test_real_command_prints_json(image_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "screen_classifier", str(image_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    result = json.loads(done.stdout)  # only JSON on stdout, even with model warnings
    assert sum(result["scores"].values()) == pytest.approx(1.0, abs=1e-3)
    assert result["top"] in result["scores"]


@pytest.mark.slow
def test_real_download_command() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "screen_classifier", "--download"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout == ""
    assert "model ready" in done.stderr
