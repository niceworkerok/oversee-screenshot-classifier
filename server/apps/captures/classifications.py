"""Classification results from the AWS pipeline (specs/spec.md FR-K1, FR-K4).

An EventBridge Pipe posts each result the screen classifier produces, in the
contract of server/ai/specs/aws-pipeline/spec.md §6.1. The caller is a machine
holding a shared secret, not a person and not an agent, so this view takes no
session, no CSRF token and no device token, and nothing else in the project
accepts the secret.

The answer decides what AWS does with the message, so each code is chosen on
purpose. 200 deletes it, including for an image this server no longer has,
which is not an error. 401 and 500 are retried until the message expires, so a
token mismatch or a database fault loses nothing. 400 is the one answer AWS
drops without retrying, so it is kept for a body that can never be used.

A classification describes a picture. Nothing may compute a category, summary
or total from it (FR-K3).
"""

from __future__ import annotations

import hmac
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import structlog
from django.conf import settings
from django.http import HttpRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.captures.models import ClassificationStatus, ImageAsset

logger = structlog.get_logger("oversee.classifications")

# The header's name as Django files it in request.META, not a secret.
TOKEN_HEADER = "HTTP_X_OVERSEE_TOKEN"  # noqa: S105
DIGEST = re.compile(r"[0-9a-f]{64}")

# Field limits, matching the model. A longer error is cut rather than refused:
# refusing would drop the result, and the start of the message is the useful part.
MAX_CATEGORY_LENGTH = 40
MAX_MODEL_LENGTH = 200
MAX_ERROR_LENGTH = 2000


class UnusableResultError(ValueError):
    """A body that can never be saved: refused with 400, which AWS does not retry."""


@dataclass(frozen=True)
class ClassificationResult:
    # None only for an object refused as too large, which was never read and so
    # has no fingerprint to match an image by.
    sha256: str | None
    status: str
    scores: dict[str, float] | None
    top: str
    error: str
    model: str
    classified_at: datetime


def parse_result(body: bytes) -> ClassificationResult:
    """Read the Pipe's body, {"result": {...}}, or raise UnusableResultError."""
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise UnusableResultError("the body is not JSON") from exc
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, dict):
        raise UnusableResultError('the body has no "result" object')

    status = result.get("status")
    if status not in ClassificationStatus.values:
        raise UnusableResultError("status is neither done nor failed")

    scores: dict[str, float] | None = None
    top = ""
    error = ""
    if status == ClassificationStatus.DONE:
        scores = _scores(result.get("scores"))
        top = top_category(scores)
    else:
        error = str(result.get("error") or "")[:MAX_ERROR_LENGTH]

    return ClassificationResult(
        sha256=_sha256(result.get("sha256")),
        status=status,
        scores=scores,
        top=top,
        error=error,
        model=_model(result.get("model")),
        classified_at=_classified_at(result.get("classified_at")),
    )


def top_category(scores: dict[str, float]) -> str:
    """The highest score; the first in message order on a tie (server/ai spec §6).

    max() keeps the first of several equal maxima, and a JSON object keeps its
    order when parsed, so this is that rule exactly.
    """
    return max(scores, key=scores.__getitem__)


def save_result(result: ClassificationResult) -> bool:
    """Store the result on its image. Returns whether an image matched.

    An update by primary key, so delivering the same result twice stores the
    same values twice and nothing else.
    """
    if result.sha256 is None:
        return False
    matched = ImageAsset.objects.filter(pk=result.sha256).update(
        classification_status=result.status,
        classification_scores=result.scores,
        classification_top=result.top,
        classification_error=result.error,
        classification_model=result.model,
        classified_at=result.classified_at,
    )
    return matched > 0


@csrf_exempt
@require_POST
def receive_result(request: HttpRequest) -> JsonResponse:
    """POST /api/v1/classifier/results, called by the EventBridge Pipe."""
    if not _token_is_valid(request):
        # The token is never logged, right or wrong.
        logger.warning("classification_refused", reason="bad_token")
        return JsonResponse({"error": "missing or wrong X-Oversee-Token"}, status=401)

    try:
        result = parse_result(request.body)
    except UnusableResultError as exc:
        logger.warning("classification_refused", reason=str(exc))
        return JsonResponse({"error": str(exc)}, status=400)

    # A database error escapes as a 500, which AWS retries.
    saved = save_result(result)
    logger.info(
        "classification_received",
        sha256=result.sha256,
        status=result.status,
        saved=saved,
    )
    return JsonResponse({"saved": saved})


def _token_is_valid(request: HttpRequest) -> bool:
    expected = settings.OVERSEE_CLASSIFIER_TOKEN
    if not expected:
        # Not configured: refuse everything, with 401 so AWS keeps the results.
        return False
    given = request.META.get(TOKEN_HEADER, "")
    return hmac.compare_digest(given.encode(), expected.encode())


def _sha256(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise UnusableResultError("sha256 is not a lowercase SHA-256 digest")
    return value


def _scores(value: Any) -> dict[str, float]:
    if not isinstance(value, dict) or not value:
        raise UnusableResultError("a done result needs a non-empty scores object")
    scores: dict[str, float] = {}
    for category, score in value.items():
        if not category or len(category) > MAX_CATEGORY_LENGTH:
            raise UnusableResultError("a score has an empty or overlong category name")
        # bool is an int to Python, and true is not a score.
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise UnusableResultError("a score is not a number")
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise UnusableResultError("a score is outside 0 to 1")
        scores[category] = float(score)
    return scores


def _model(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_MODEL_LENGTH:
        raise UnusableResultError("model is missing or too long")
    return value


def _classified_at(value: Any) -> datetime:
    if not isinstance(value, str):
        raise UnusableResultError("classified_at is missing")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise UnusableResultError("classified_at is not an ISO 8601 time") from exc
    if moment.tzinfo is None:
        raise UnusableResultError("classified_at has no time zone")
    return moment
