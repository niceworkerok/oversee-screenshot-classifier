"""Lambda entry point: an SQS event in, callbacks to Django out.

See specs/aws-pipeline/design.md section 3.2. This is the empty skeleton
(task A-04); the steps arrive in tasks A-05 to A-08.
"""

from __future__ import annotations

from typing import Any


def handler(event: dict[str, Any], context: object) -> dict[str, list[dict[str, str]]]:
    """Process one SQS batch and return the messages SQS should retry."""
    failures: list[dict[str, str]] = []
    return {"batchItemFailures": failures}
