# Design: Screenshot Classification on AWS (S3 + Lambda)

Related: [spec.md](spec.md) · [tasks.md](tasks.md) ·
[classifier design](../screenshot-classifier/design.md)

## 1. Architecture

```
                         ┌──────────────── AWS account ─────────────────────────────────┐
 Django (BlobStore) ──►  │  S3 bucket                                                   │
   writes original       │   assets/…  ── "object created" ──►  SQS queue               │
                         │   thumbs/…    (ignored)                  │                    │
                         │                                          ▼  (max 5 at once)   │
                         │                                   Lambda (container image)    │
                         │                                   - screen_classifier + model │
                         │                                                 │             │
                         │   CloudWatch alarm                              │ reads token │
                         │   (oldest message too old)                      ▼             │
                         │                                         Secrets Manager       │
                         └──────────────────────────────────────────┬───────────────────┘
                                                                    │ HTTPS POST + token
                                                                    ▼
                                                Django  /internal/classifications
```

The pieces, in plain words:

| Piece | What it does |
|---|---|
| **S3 bucket** | Stores the screenshots. Sends an event when a new original is saved. |
| **SQS queue** | A waiting line of "please classify this" messages. It holds them until the Lambda is free, and retries them when something fails. |
| **Lambda** | Runs our Python code when there is a message. AWS starts and stops copies of it by itself. |
| **ECR** | Stores the Lambda's container image (our code + torch + the model). |
| **Secrets Manager** | Keeps the token the Lambda uses to call Django. |
| **CloudWatch** | Collects logs and numbers, and raises the alarm. |

## 2. Choices and why

### 2.1 S3 → SQS → Lambda, not S3 → Lambda

S3 can start a Lambda directly. We put an SQS queue in between, because:

- **A cap on copies.** The queue lets us say "at most 5 Lambdas at once" (FR-A8). Without it,
  1,000 uploads could start up to 1,000 copies, hit Django all at once, and cost a lot.
- **Clear retries.** A failed message goes back in the queue and is tried again after the
  visibility timeout, until the queue's retention period ends (FR-A5).
- **Nothing lost when Django is down.** Messages wait in the queue (up to 4 days by default)
  until Django is back. A message still failing when the 4 days run out is deleted by SQS, and
  that image is never classified. There is no dead-letter queue to catch it.

### 2.2 Results by HTTPS callback

| Option | Good | Bad |
|---|---|---|
| **A. Lambda calls a Django endpoint** (chosen) | Scores land in Django's own database, where the review screens can filter by them. One owner of the data. | Django must be reachable from AWS over HTTPS and must check a token. |
| B. Lambda writes to DynamoDB | Django is not called at all. | A second database; Django has to read from AWS to show or filter scores. |
| C. Lambda writes `results/<key>.json` to S3 | Simplest on the AWS side. | Django needs a job to import the files; easy to fall out of sync. |

A fits best: the main project's data rules (access logs, retention) live in Django, so the
scores should too.

### 2.3 Container image, not a zip

torch, transformers, and the model files together are about 3 GB. A zip Lambda allows only
250 MB unpacked. A container image Lambda allows up to 10 GB, so the model can be baked in
(FR-A9) and the Lambda never needs internet access to Hugging Face.

## 3. The Lambda function

### 3.1 Code layout

```
server/ai/aws/
  handler.py          # Lambda entry point: SQS event in, callbacks out
  events.py           # turn an SQS message into (bucket, key) records
  callback.py         # send the result to Django, with token and timeout
  Dockerfile          # Lambda Python base image + CPU torch + package + model
  template.yaml       # AWS SAM template: bucket notification, queue, Lambda, IAM, alarm
  samconfig.toml      # deploy settings per environment (dev, prod)
  README.md           # how to build, test locally, and deploy
tests/aws/            # unit tests with fakes for S3 and the callback
```

### 3.2 What the handler does

```python
# server/ai/aws/handler.py (sketch)
import screen_classifier

screen_classifier.warmup()        # runs once per Lambda copy, during the "init" phase

def handler(event, context):
    failures = []
    for message in event["Records"]:                      # SQS batch, size 1 by default
        for record in s3_records(message):                # usually one per message
            if not is_original_image(record.key):
                continue                                  # FR-A7: thumbs, previews, other files
            try:
                data = read_object(record, max_bytes=50 * 2**20)    # into memory only (NFR-A4)
                result = screen_classifier.classify(data)
                send_callback(record, status="done", result=result)
            except (screen_classifier.InvalidImageError, TooLargeError, MissingObjectError) as e:
                send_callback(record, status="failed", error=str(e))  # FR-A4: no retry
            except Exception:
                logger.exception("classification failed", extra={"message_id": message["messageId"]})
                failures.append({"itemIdentifier": message["messageId"]})  # FR-A5: retry
    return {"batchItemFailures": failures}
```

Notes:

- **Keys in S3 events are URL-encoded.** A space arrives as `+`. `s3_records()` decodes them
  with `urllib.parse.unquote_plus` before use.
- **Partial batch failures.** Returning `batchItemFailures` tells SQS to retry only the failed
  messages, not the whole batch. The event source mapping turns on `ReportBatchItemFailures`.
- **A failed `failed` callback is retried too.** If Django cannot be reached while reporting a
  bad image, the message is retried like any other failure.
- **Logs.** The handler logs the message id, the S3 ETag, the status, and timings. It never logs
  the key, the token, or the image (NFR-A5).
- **Callback timeout** is 10 s, with no retry inside the Lambda. Retries are the queue's job.

### 3.3 Lambda settings

| Setting | Value | Why |
|---|---|---|
| Package type | Container image | §2.3 |
| Architecture | x86_64 | Matches our measurements. arm64 is often ~20% cheaper; tried later (task A-17). |
| Memory | 4096 MB (start) | Load peak is about 2.2 GB. Lambda gives more CPU with more memory (1 vCPU at 1,769 MB), and speed depends on CPU. Tuned in task A-14. |
| Timeout | 60 s | Covers a cold start plus one classification. |
| Batch size | 1 | One image per run keeps retries and timing simple. |
| Maximum concurrency | 5 | FR-A8. Set on the SQS event source mapping. |
| Ephemeral storage (`/tmp`) | 512 MB (minimum) | Not used; images stay in memory. |
| Environment | `HF_HUB_OFFLINE=1`, `HF_HOME=/opt/hf`, `SCREEN_CLASSIFIER_CONFIG` (optional), `CALLBACK_URL`, `CALLBACK_SECRET_ARN`, `ORIGINALS_PREFIX` | FR-A9, FR-A10 |

### 3.4 Cold starts

A "cold start" is when AWS starts a new copy of the Lambda. It must download the container
image (AWS caches it) and run our start-up code, which loads the model (about 8–9 s on the
laptop, see the classifier's `eval/RESULTS.md`).

- Lambda gives the start-up ("init") phase **10 seconds**. If loading takes longer, Lambda runs
  the start-up again inside the first request, which then counts against the 60 s timeout.
  This works, but wastes time on each cold start. Task A-12 measures it.
- SnapStart (which saves a warm copy) does not support container images, so it is not an option.
- Provisioned concurrency ("always warm" copies) costs money every hour. Not used in the PoC,
  because classification is background work (NFR-A2).
- If cold starts are too slow, the best fix is a smaller image: precompute the category
  vectors at build time and ship only the image half of the model (about 93M of 375M numbers).
  That also removes the 2.2 GB loading peak. See task A-16.

### 3.5 Container image

```dockerfile
# server/ai/aws/Dockerfile (sketch)
FROM public.ecr.aws/lambda/python:3.12

# CPU-only torch first; the default Linux wheel includes CUDA and is several GB.
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu
COPY pyproject.toml README.md ./
COPY screen_classifier ./screen_classifier
RUN pip install .

# Bake the pinned model into the image (FR-A9). The build needs internet; the Lambda does not.
ENV HF_HOME=/opt/hf
RUN python -m screen_classifier --download

COPY aws/handler.py aws/events.py aws/callback.py ${LAMBDA_TASK_ROOT}/aws/
ENV HF_HUB_OFFLINE=1
CMD ["aws.handler.handler"]
```

The handler files are copied as an `aws` package, not flat, because they import each other as
`aws.events` and `aws.callback`.

The image is built and pushed to ECR by `sam build` and `sam deploy`.

## 4. The callback contract

`POST {CALLBACK_URL}` with `Authorization: Bearer <token>` and the JSON body from spec §6.

- **Django answers `2xx`:** done. Any `2xx` means the result is saved (or was already saved).
- **`4xx` other than 429:** the request is wrong (for example, an unknown key or a bad token).
  Treated as a failure, so it is retried until the message expires. Retrying does not fix a
  wrong request, so these show up as the waiting-too-long alarm.
- **`429`, `5xx`, or timeout:** retried by the queue.
- **Same request twice:** Django must update the existing result, not add a second one
  (FR-A6). Matching is by `bucket` + `key`.

The token is a long random string stored in Secrets Manager, read once per Lambda copy, and
also given to Django through its settings. To change it, add the new token to Django, update
the secret, then remove the old one from Django.

The endpoint is built in the main Django project. Its schema goes into the main OpenAPI file
(constitution P6).

## 5. Permissions (least privilege)

The Lambda's role may only:

- `s3:GetObject` on `arn:aws:s3:::<bucket>/<originals prefix>*`
- `s3:ListBucket` on `arn:aws:s3:::<bucket>`, limited by an `s3:prefix` condition to the
  originals prefix. Without it, S3 answers a missing object with `AccessDenied` instead of
  `NoSuchKey`, and the Lambda cannot tell a deleted screenshot (reported as `failed`, FR-A4)
  from a real permission problem (retried, FR-A5).
- `secretsmanager:GetSecretValue` on its one secret
- `sqs:ReceiveMessage`, `sqs:DeleteMessage`, `sqs:GetQueueAttributes` on its queue
- write its own CloudWatch logs

It has no `s3:PutObject`, so it cannot change screenshots or trigger itself (FR-A7). The bucket
is encrypted (SSE-S3 or SSE-KMS) and blocks public access. The queue uses SSE.

## 6. Deployment

The whole pipeline is one **AWS SAM** template (`template.yaml`). SAM is AWS's tool for
Lambda projects; it is a shorter form of CloudFormation.

```bash
cd server/ai
sam build                        # builds the container image (needs Docker)
sam deploy --config-env dev      # creates or updates everything in the dev account
```

The template creates: the SQS queue, the queue policy that lets S3 send to it, the bucket's
event notification (prefix filter + suffix filters), the Lambda and its role, the event source
mapping (batch size 1, max concurrency 5, partial failures on), the secret, and a CloudWatch
alarm on the queue's `ApproximateAgeOfOldestMessage` above 1 hour.

If the bucket already exists (created by the main project), the template only adds the
notification and queue. Who owns the bucket is part of spec §10, decision 1.

SQS settings: visibility timeout 6 × the Lambda timeout (360 s, AWS's advice), message
retention 4 days, no redrive policy (no DLQ). A failing message is therefore retried about every
6 minutes, roughly 960 times, before it expires.

## 7. Testing

- **Unit tests** (fast, in CI): event parsing (URL-encoded keys, several records, non-S3
  messages), prefix and suffix filtering, the size limit, error routing (bad image → `failed`
  callback; other errors → `batchItemFailures`), and the callback client (token header, timeout,
  status codes). S3 and HTTP are replaced by fakes. The classifier is replaced by
  `FakeBackend`, as in the classifier tests.
- **Local container test:** run the image with the Lambda Runtime Interface Emulator (built into
  the AWS base image) and send it a saved SQS event. This checks the model loads offline inside
  the image.
- **End-to-end test** in the dev account: upload test images, receive callbacks on a small test
  endpoint, and check AC-A1 to AC-A7.

## 8. Cost (rough estimate, to be measured)

Lambda price (x86, us-east-1, at the time of writing): about $0.0000167 per GB-second, plus
$0.20 per million requests. SQS, Secrets Manager, and CloudWatch are small next to it.

Example: the PoC load from the main design, 20 devices × 2 displays × one capture per 30 s ×
8 hours = 38,400 screenshots a day. If one run takes about 1.5 s at 4 GB (a guess until task
A-14), that is 6 GB-s each:

```
38,400 × 6 GB-s × $0.0000167 ≈ $3.85 per day ≈ $85 per 22-day month
```

Identical frames are stored once as one `ImageAsset`, so the real number of new objects (and
the cost) is likely lower. Cold starts and the container image storage in ECR (about $0.10 per
GB per month) add a little. Task A-14 replaces this guess with measured numbers.

## 9. Relation to the existing docs

- The classifier package (`screen_classifier`) and its spec are unchanged. The Lambda calls
  `classify()` like any other caller.
- This design **replaces** the database worker loop in the classifier design §5 and tasks T-15
  and T-16. Task A-01 marks those as replaced.
- The main design §12 already plans S3 behind `BlobStore`. This pipeline listens to that bucket.

## 10. Risks

| Risk | What we do |
|---|---|
| Cold start longer than the 10 s init phase | Measure (A-12). If too slow, ship a smaller image without the text encoder (A-16). |
| Lambda slower than the laptop | Tune memory (more memory = more CPU) in A-14, and lower `max_num_patches` if needed. |
| Django down or slow | SQS keeps messages and retries; waiting-too-long alarm. Concurrency cap protects Django. |
| Failure lasts longer than 4 days | The message expires and the image is never classified. No DLQ by decision; the alarm is the only warning. |
| A permanent failure (bad token, unknown key) | Retried about 960 times before it expires, each a paid Lambda run. The alarm shows it within an hour. |
| Burst of uploads raises the bill | Concurrency cap; cost alarm on the account. |
| Token leak | Stored only in Secrets Manager and Django settings; never logged; can be rotated (§4). |
| Same event delivered twice | Callback is an update keyed by bucket + key (FR-A6). |
| Image too big for memory | 50 MB object limit before download, and the classifier's 50-megapixel limit. |
