"""Offline end-to-end check of the handler with the real model (task A-10a).

It stands in for the container test (A-10) until the image can be built,
and covers less: not the image, not Lambda's read-only filesystem. It runs in
a separate Python process, as tests/test_offline.py does, because
huggingface_hub reads HF_HUB_OFFLINE once, when it is first imported, and
because importing aws.handler with AWS_LAMBDA_FUNCTION_NAME set loads the model.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

NETWORK_MARKER = "NETWORK ATTEMPT BLOCKED"
SCRIPT = f"""
import io, json, socket, sys

def refuse(*args, **kwargs):
    print("{NETWORK_MARKER}", file=sys.stderr)
    raise OSError("network blocked by test_offline_end_to_end.py")

socket.socket.connect = refuse
socket.socket.connect_ex = refuse
socket.create_connection = refuse

import screen_classifier
import aws.handler as h  # loads the model here, as in Lambda's init phase
loaded_at_import = screen_classifier._default is not None

from PIL import Image
from aws.callback import SecretToken
from tests.aws.fakes import FakeS3

buffer = io.BytesIO()
Image.new("RGB", (1280, 720), (0, 90, 160)).save(buffer, format="PNG")
data = buffer.getvalue()

class Secrets:
    def get_secret_value(self, *, SecretId):
        return {{"SecretString": "token"}}

sent = []
deps = h.Deps(
    settings=h.Settings("https://django.invalid/internal/classifications", "arn", "assets/"),
    s3=FakeS3({{("oversee-screenshots", "assets/ab/cd/shot.png"): data}}),
    token=SecretToken(Secrets(), "arn"),
    classify=screen_classifier.classify,
    send=lambda url, token, body: sent.append(body),
)
record = {{
    "eventSource": "aws:s3",
    "eventName": "ObjectCreated:Put",
    "s3": {{
        "bucket": {{"name": "oversee-screenshots"}},
        "object": {{"key": "assets/ab/cd/shot.png", "size": len(data), "eTag": "e"}},
    }},
}}
event = {{"Records": [{{"messageId": "m-1", "body": json.dumps({{"Records": [record]}})}}]}}
result = h.process(event, deps)
print(json.dumps({{
    "loaded_at_import": loaded_at_import,
    "result": result,
    "sent": sent,
    "direct": screen_classifier.classify(data),
}}))
"""


@pytest.mark.slow
def test_handler_classifies_offline_with_the_real_model() -> None:
    # Needs the model in the normal cache: run `python -m screen_classifier
    # --download` once with internet. The other slow tests do the same.
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "AWS_LAMBDA_FUNCTION_NAME": "a-10a-test"}
    env.pop("SCREEN_CLASSIFIER_CONFIG", None)
    done = subprocess.run(
        [sys.executable, "-c", SCRIPT], capture_output=True, text=True, cwd=ROOT, env=env
    )
    assert done.returncode == 0, done.stderr
    assert NETWORK_MARKER not in done.stderr

    output = json.loads(done.stdout.strip().splitlines()[-1])
    assert output["loaded_at_import"] is True
    assert output["result"] == {"batchItemFailures": []}
    [body] = output["sent"]
    assert body["status"] == "done"
    assert (body["bucket"], body["key"]) == ("oversee-screenshots", "assets/ab/cd/shot.png")
    # NFR-A7: the handler gives the same scores as calling the package directly.
    assert body["scores"] == pytest.approx(output["direct"]["scores"])
    assert body["top"] == output["direct"]["top"] == "other"
