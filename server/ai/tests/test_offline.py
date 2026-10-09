"""Offline checks (spec NFR-4, AC-4).

Each test runs the CLI in a separate Python process, because
huggingface_hub reads HF_HUB_OFFLINE once, when it is first imported.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

# Runs the CLI with every new network connection failing, and writes a
# marker to stderr for each attempt. The marker matters: huggingface_hub
# catches a failed connection and falls back to the cache, so without it a
# network attempt would go unnoticed.
NETWORK_MARKER = "NETWORK ATTEMPT BLOCKED"
NO_NETWORK = f"""
import runpy, socket, sys

def refuse(*args, **kwargs):
    print("{NETWORK_MARKER}", file=sys.stderr)
    raise OSError("network blocked by test_offline.py")

socket.socket.connect = refuse
socket.socket.connect_ex = refuse
socket.create_connection = refuse
sys.argv = ["screen_classifier", *sys.argv[1:]]
runpy.run_module("screen_classifier", run_name="__main__")
"""


def run_cli(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", NO_NETWORK, *args],
        capture_output=True,
        text=True,
        env={**os.environ, "HF_HUB_OFFLINE": "1", **env},
    )


def test_missing_model_offline_gives_clear_steps(tmp_path: Path) -> None:
    # An empty HF_HOME: the model is not in the cache, and there is no internet.
    done = run_cli("--download", env={"HF_HOME": str(tmp_path / "hf")})
    assert done.returncode == 1
    assert NETWORK_MARKER not in done.stderr
    assert done.stdout == ""
    assert "cannot load model 'google/siglip2-base-patch16-naflex'" in done.stderr
    assert "python -m screen_classifier --download" in done.stderr


@pytest.mark.slow
def test_classifies_offline_from_the_cache(tmp_path: Path) -> None:
    # Needs the model in the normal cache: run `python -m screen_classifier
    # --download` once with internet. The other slow tests do the same.
    image = tmp_path / "shot.png"
    Image.new("RGB", (1280, 720), (0, 90, 160)).save(image)
    done = run_cli(str(image), env={})
    assert done.returncode == 0, done.stderr
    assert NETWORK_MARKER not in done.stderr
    assert '"top": "other"' in done.stdout
