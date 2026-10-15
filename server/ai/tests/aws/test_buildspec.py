from pathlib import Path

import yaml

BUILDSPEC = Path(__file__).resolve().parents[2] / "aws" / "buildspec.yml"


def test_every_build_command_is_a_string() -> None:
    # CodeBuild rejects a command that YAML reads as a mapping, for example an
    # unquoted `- echo "image tag: $TAG"`, with YAML_FILE_ERROR.
    spec = yaml.safe_load(BUILDSPEC.read_text(encoding="utf-8"))

    for name, phase in spec["phases"].items():
        for index, command in enumerate(phase["commands"]):
            assert isinstance(command, str), f"{name} command {index} is {command!r}"
