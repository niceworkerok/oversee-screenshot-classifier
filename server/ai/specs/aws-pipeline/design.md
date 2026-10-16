# Design: Screenshot Classification on AWS (S3 + Lambda)

Related: [spec.md](spec.md) · [tasks.md](tasks.md) ·
[classifier design](../screenshot-classifier/design.md)

## 1. Architecture

```
                         ┌──────────────── AWS account ─────────────────────────────────┐
 Django (BlobStore) ──►  │  S3 bucket                                                   │
   writes original       │   assets/…  ── "object created" ──►  SQS input queue         │
                         │   thumbs/…    (ignored)                  │                    │
                         │                                          ▼  (max 5 at once)   │
                         │                                   Lambda (container image)    │
                         │                                   - screen_classifier + model │
                         │   CloudWatch alarms                             │             │
                         │   (oldest message too old,                      ▼             │
                         │    on both queues)                      SQS results queue     │
                         └──────────────────────────────────────────▲───────────────────┘
                                                                    │ HTTPS, outgoing only:
                                                                    │ receive, then delete
                                                Django fetcher (private network)
```

The pieces, in plain words:

| Piece | What it does |
|---|---|
| **S3 bucket** | Holds each screenshot only until it is classified; the Lambda then deletes it (spec FR-A13), and a lifecycle rule removes anything left after 7 days. Sends an event when a new original is saved. |
| **SQS input queue** | A waiting line of "please classify this" messages. It holds them until the Lambda is free, and retries them when something fails. |
| **Lambda** | Runs our Python code when there is a message. AWS starts and stops copies of it by itself. |
| **SQS results queue** | Holds each finished result until Django fetches it. |
| **Django fetcher** | A small process on the Django side that asks the results queue for new messages, saves them, and deletes them. |
| **ECR** | Stores the Lambda's container image (our code + torch + the model). |
| **CloudWatch** | Collects logs and numbers, and raises the alarms. |

Django runs in a private network. It can make outgoing HTTPS connections to AWS, but nothing
outside can connect to it. Every arrow that touches Django therefore starts at Django.

## 2. Choices and why

### 2.1 S3 → SQS → Lambda, not S3 → Lambda

S3 can start a Lambda directly. We put an SQS queue in between, because:

- **A cap on copies.** The queue lets us say "at most 5 Lambdas at once" (FR-A8). Without it,
  1,000 uploads could start up to 1,000 copies and cost a lot.
- **Clear retries.** A failed message goes back in the queue and is tried again after the
  visibility timeout, until the queue's retention period ends (FR-A5).
- **Nothing lost during a short failure.** Messages wait in the queue (up to 4 days by default)
  until the failure is fixed. A message still failing when the 4 days run out is deleted by SQS, and
  that image is never classified. There is no dead-letter queue to catch it.

### 2.2 Results through a queue that Django fetches from

| Option | Good | Bad |
|---|---|---|
| **A. Results queue, Django fetches** (chosen) | Works from a private network, because Django only makes outgoing calls. Results wait safely while Django is stopped (up to 14 days). Scores still land in Django's own database. No token or public endpoint to protect. | Django needs an AWS access key and one long-running fetcher process. |
| B. Lambda calls a Django endpoint over HTTPS | No process on the Django side; results arrive at once. | Impossible here: Django is in a private network and cannot be reached from AWS. |
| C. Lambda writes to DynamoDB | Django is not called at all. | A second database; Django has to read from AWS to show or filter scores. |
| D. Lambda writes `results/<key>.json` to S3 | Simplest on the AWS side. | Django has to list the bucket to find new files and remember which it has read; easy to fall out of sync. |

A fits best. The main project's data rules (access logs, retention) live in Django, so the
scores should too, and a queue is the simplest way for a private Django to collect them. B was
the earlier choice, dropped on 2026-10-13 when it turned out Django is not reachable from AWS.

### 2.3 Container image, not a zip

torch, transformers, and the model files together are about 3 GB. A zip Lambda allows only
250 MB unpacked. A container image Lambda allows up to 10 GB, so the model can be baked in
(FR-A9) and the Lambda never needs internet access to Hugging Face.

## 3. The Lambda function

### 3.1 Code layout

```
server/ai/aws/
  handler.py          # Lambda entry point: SQS event in, results out
  events.py           # turn an SQS message into (bucket, key) records
  results.py          # put the result in the results queue
  Dockerfile          # Lambda Python base image + CPU torch + package + model
  buildspec.yml       # CodeBuild: build the image, run the container check, push to ECR
  container_check.py  # run inside the built image by CodeBuild, offline and read-only
specs/aws-pipeline/
  console-setup.md    # click-through guide: every Console screen and value, and removal
tests/aws/            # unit tests with fakes for S3 and the results queue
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
                send_result(record, status="done", result=result)
            except MissingObjectError:
                continue                                  # FR-A4: already done, or deleted; send nothing
            except (screen_classifier.InvalidImageError, TooLargeError) as e:
                send_result(record, status="failed", error=str(e))    # FR-A4: no retry
            except Exception:
                logger.exception("classification failed", extra={"message_id": message["messageId"]})
                failures.append({"itemIdentifier": message["messageId"]})  # FR-A5: retry
                continue
            delete_original(record)                       # FR-A13: only after the result is sent
    return {"batchItemFailures": failures}
```

Notes:

- **Keys in S3 events are URL-encoded.** A space arrives as `+`. `s3_records()` decodes them
  with `urllib.parse.unquote_plus` before use.
- **Partial batch failures.** Returning `batchItemFailures` tells SQS to retry only the failed
  messages, not the whole batch. The event source mapping turns on `ReportBatchItemFailures`.
- **A failed send is retried.** If the results queue cannot be reached, even while reporting a
  bad image, the input message is retried like any other failure. The image is not deleted, so
  the retry can still read it.
- **Deleting the original (added 2026-10-16).** After the result is sent, `done` or `failed`,
  the handler deletes the object. Sending first and deleting second means a crash between the
  two leaves an image that is classified again on retry (a harmless duplicate result), never a
  deleted image with no result. A failed delete is logged as a warning and the message is not
  retried, because the result is already sent; the lifecycle rule (§6) removes the leftover.
- **A missing object sends nothing.** `NoSuchKey` means the image was already classified and
  deleted by an earlier run of the same event, or Django deleted the screenshot first. Sending
  `failed` there would let a repeated event overwrite a good `done` result in Django, so the
  handler logs it and moves on.
- **Logs.** The handler logs the message id, the S3 ETag, the status, and timings. It never logs
  the key or the image (NFR-A5).
- **Sending** uses the boto3 SQS client with its default retries. Anything that still fails is
  retried by the input queue.

### 3.3 Lambda settings

| Setting | Value | Why |
|---|---|---|
| Package type | Container image | §2.3 |
| Architecture | x86_64 | Matches our measurements. arm64 is often ~20% cheaper; tried later (task A-17). |
| Memory | 3008 MB (planned 4096) | Load peak is about 2.2 GB. Lambda gives more CPU with more memory (1 vCPU at 1,769 MB), and speed depends on CPU. The dev account allows at most 3008 MB; more needs a quota increase from AWS Support. Tuned in task A-14. |
| Timeout | 300 s (planned 60) | Covers a cold start plus one classification. 60 s was too short for the first cold starts (§3.4). |
| Batch size | 1 | One image per run keeps retries and timing simple. |
| Maximum concurrency | 5 | FR-A8. Set on the SQS event source mapping. |
| Ephemeral storage (`/tmp`) | 512 MB (minimum) | Not used; images stay in memory. |
| Environment | `HF_HUB_OFFLINE=1`, `HF_HOME=/opt/hf`, `SCREEN_CLASSIFIER_CONFIG` (optional), `RESULTS_QUEUE_URL`, `ORIGINALS_PREFIX` | FR-A9, FR-A10 |

### 3.4 Cold starts

A "cold start" is when AWS starts a new copy of the Lambda. It must download the container
image (AWS caches it) and run our start-up code, which loads the model (about 8–9 s on the
laptop, see the classifier's `eval/RESULTS.md`).

- Lambda gives the start-up ("init") phase **10 seconds**. If loading takes longer, Lambda runs
  the start-up again inside the first request, which then counts against the timeout.
- **What happened on 2026-10-13.** The first runs on new copies hit this: the init phase timed
  out at 10 s, and the start-up repeated inside the request took longer than the 60 s timeout,
  so each run failed and the next retry started from scratch. The first attempt took about 35 s
  before it even began reading the weights; a later one read them in under a second but still
  timed out. The likely cause is that Lambda reads a container image from storage piece by
  piece the first time a new copy touches it, plus the slower CPU at 3008 MB. With a 300 s
  timeout the start-up finishes and classification works; a later upload got its result in
  about a minute. The real numbers are task A-12's.
- **SnapStart** (which saves a warm copy after start-up) was listed in the Console on
  2026-10-13 as supporting container images with Python 3.12. This design first said it did
  not. It may fix slow cold starts and is the first thing task A-12 should try. Its own
  constraints (for example, anything random or time-based at start-up) must be checked first.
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

COPY aws/handler.py aws/events.py aws/results.py ${LAMBDA_TASK_ROOT}/aws/
ENV HF_HUB_OFFLINE=1
CMD ["aws.handler.handler"]
```

The handler files are copied as an `aws` package, not flat, because they import each other as
`aws.events` and `aws.results`.

The image is built by AWS CodeBuild from `aws/buildspec.yml` and pushed to ECR, tagged with the
short commit id. A build from a zip in S3 has no commit id, so it is tagged `build-<number>` with
the CodeBuild build number instead. The developer's machine needs no Docker (see §6).

## 4. The results queue contract

The Lambda sends one message per image to the results queue, with the JSON body from spec §6.
The queue is a standard SQS queue (not FIFO), encrypted, with these settings:

| Setting | Value | Why |
|---|---|---|
| Message retention | 14 days (the maximum) | Results survive a long stop of the Django fetcher. |
| Visibility timeout | 60 s | Time for Django to save one batch before the messages come back. |
| Receive wait time | 20 s | Long polling: one request waits up to 20 s for messages, so an idle fetcher costs almost nothing. |
| Dead-letter queue | none | Same choice as the input queue. A result Django cannot save stays until it expires; the alarm shows it. |

### 4.1 The Django fetcher

The fetcher is built in the main project (task A-15). It is a long-running process, for
example a management command, that loops:

1. Receive up to 10 messages with a 20 s wait.
2. For each message, save the result as an update matched by `bucket` + `key` (FR-A6). The
   same result can arrive twice, and saving it again does no harm.
3. Delete each message only after its result is saved (FR-A12). A message whose save fails is
   not deleted, so it comes back after the visibility timeout.

Messages are not in order. Two messages for the same image only happen when the same event was
classified twice, and both carry the same result, so the order does not matter.

The fetcher signs in with an access key of its own IAM user (§5). The key is kept only in the
Django server's environment or secret store, and never logged. To change it, create a second
key for the same user, switch Django to it, then delete the old one.

With no endpoint, nothing is added to the main OpenAPI schema (constitution P6 covers the HTTP
API). The message format in spec §6 is the contract between the Lambda and the fetcher.

## 5. Permissions (least privilege)

The Lambda's role may only:

- `s3:GetObject` and `s3:DeleteObject` on `arn:aws:s3:::<bucket>/<originals prefix>*`. The
  delete is for FR-A13, removing each original once its result is sent.
- `s3:ListBucket` on `arn:aws:s3:::<bucket>`. Without it, S3 answers a missing object with
  `AccessDenied` instead of `NoSuchKey`, and the Lambda cannot tell an already-deleted screenshot
  (skipped with no result, FR-A4) from a real permission problem (retried, FR-A5). It is not
  narrowed with an `s3:prefix` condition, because a `GetObject` request carries no prefix, so the
  condition would likely not match and S3 would still answer `AccessDenied`. Listing shows key
  names only, never image bytes. The end-to-end test (A-13) checks that a missing object gives
  no result and no retry.
- `sqs:ReceiveMessage`, `sqs:DeleteMessage`, `sqs:GetQueueAttributes` on the input queue
- `sqs:SendMessage` on the results queue
- write its own CloudWatch logs

It has no `s3:PutObject`, so it cannot add or change screenshots, and it cannot trigger itself:
a delete is not an "object created" event, which is all the bucket notification sends (FR-A7).

Django's fetcher has its own IAM user, with an access key and one policy that allows only
`sqs:ReceiveMessage`, `sqs:DeleteMessage`, and `sqs:GetQueueAttributes` on the results queue. It
cannot read screenshots or send messages. (Writing screenshots to S3 through `BlobStore` is the
main project's own permission, spec §10 decision 1.)

The bucket is encrypted (SSE-S3 or SSE-KMS) and blocks public access. Both queues use SSE.

## 6. Deployment

Everything is set up by hand in the AWS Console, following
[console-setup.md](console-setup.md). The developer's machine cannot run Docker or install the
AWS tools, so nothing is built or deployed from it:

- **The image** is built by an AWS CodeBuild project that reads the source from a zip of `server/ai` in S3 (made with `git archive`) and runs
  `aws/buildspec.yml`. The build runs `aws/container_check.py` inside the new image with the
  network off and a read-only filesystem, as Lambda has, and pushes the image to ECR only if
  the check passes.
- **Everything else** is created screen by screen: the budget, the ECR repository, the bucket,
  the input queue and its policy that lets S3 send to it, the results queue, the Lambda's role,
  Django's IAM user and access key, the Lambda and its SQS trigger (batch size 1, maximum
  concurrency 5, partial batch failures on), the bucket's event notification, and a CloudWatch
  alarm on each queue's `ApproximateAgeOfOldestMessage` above 1 hour.

The bucket has a lifecycle rule that expires objects under the originals prefix 7 days after
upload (spec FR-A13). Normally the Lambda has deleted each image within a minute or two, so the
rule only catches leftovers: a failed delete, or an image whose input message expired after 4
days of failures. 7 days is longer than those 4 days, so the rule never removes an image that
is still waiting to be classified.

The bucket notification filters on the originals prefix only. S3 allows one suffix per
notification, so filtering on five image suffixes would take five notifications; the Lambda
already skips non-image keys (FR-A7), at the cost of one short run per skipped object.

The trade-off of a hand-made setup is that it can drift from the guide, and it cannot be
recreated or removed in one action. The guide is therefore the record: it lists every value,
and a change in the Console is a change to the guide first (constitution P8). It also has a
removal section, in order.

If the bucket already exists (created by the main project), the guide's bucket section is
skipped and only the notification is added. Who owns the bucket is part of spec §10, decision 1.

Input queue settings: visibility timeout 360 s, message retention 4 days, no redrive policy
(no DLQ). A failing message is therefore retried about every 6 minutes, roughly 960 times,
before it expires. The 360 s was chosen as 6 × the planned 60 s Lambda timeout (AWS's advice).
With the 300 s timeout it is only 1.2 ×, which still meets Lambda's rule that it be longer than
the function timeout; whether to raise it is decided with A-12, once cold starts are fixed.

## 7. Testing

- **Unit tests** (fast, in CI): event parsing (URL-encoded keys, several records, non-S3
  messages), prefix and suffix filtering, the size limit, error routing (bad image → `failed`
  result; other errors → `batchItemFailures`), and the results sender (message body, queue URL,
  a failed send). S3 and SQS are replaced by fakes. The classifier is replaced by
  `FakeBackend`, as in the classifier tests.
- **Offline end-to-end test** (slow, local): the handler with the real model and the network
  blocked, outside the container (task A-10a).
- **Container check** in CodeBuild: `aws/container_check.py` runs inside the built image with
  `--network none --read-only --tmpfs /tmp`. It loads the model as Lambda's init phase does,
  classifies a drawn image through `process()` with a fake S3, and calls the real `handler()`
  entry point with an empty batch. This checks the model is inside the image and loads offline
  on a read-only filesystem.
- **End-to-end test** in the dev account: upload test images, read the results with the SQS
  Console's "Poll for messages" (no Django needed), and check AC-A1 to AC-A7.

## 8. Cost (rough estimate, to be measured)

Lambda price (x86, us-east-1, at the time of writing): about $0.0000167 per GB-second, plus
$0.20 per million requests. SQS and CloudWatch are small next to it.

Example: the PoC load from the main design, 20 devices × 2 displays × one capture per 30 s ×
8 hours = 38,400 screenshots a day. If one run takes about 1.5 s at 4 GB (a guess until task
A-14), that is 6 GB-s each:

```
38,400 × 6 GB-s × $0.0000167 ≈ $3.85 per day ≈ $85 per 22-day month
```

The results queue adds about 3 requests a minute for the idle fetcher plus one send and one
receive per image, well inside SQS's free 1 million requests a month.

Identical frames are stored once as one `ImageAsset`, so the real number of new objects (and
the cost) is likely lower. S3 storage stays small, because each image is deleted once classified
(FR-A13): the bucket holds only the images still in the input queue, plus at most 7 days of
leftovers. Cold starts and the container image storage in ECR (about $0.10 per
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
| Cold start longer than the 10 s init phase | Happened (§3.4). Timeout raised to 300 s; try SnapStart and measure (A-12); if still slow, ship a smaller image without the text encoder (A-16). |
| Lambda slower than the laptop | Tune memory (more memory = more CPU) in A-14, and lower `max_num_patches` if needed. |
| Django or its fetcher stopped | Results wait in the results queue for up to 14 days; its waiting-too-long alarm fires after an hour. |
| A result Django cannot save | Not deleted, so it is fetched again every 60 s until it expires; the results queue alarm shows it. |
| Failure lasts longer than 4 days | The message expires and the image is never classified. No DLQ by decision; the alarm is the only warning. The image stays in S3 until the lifecycle rule removes it at 7 days. |
| Deleting the original fails | Logged as a warning; the result is already sent, so nothing is retried. The lifecycle rule removes the image after 7 days. |
| A permanent failure (for example the send permission missing) | Retried about 960 times before it expires, each a paid Lambda run. The alarm shows it within an hour. |
| Burst of uploads raises the bill | Concurrency cap; cost alarm on the account. |
| Console setup drifts from the guide | The guide is the record; Console changes go into the guide first. Screenshots of each section are checked during setup. |
| Django's access key leaks | It can only read and delete results, not screenshots. Never logged; can be rotated (§4.1). |
| Same event delivered twice | Before the delete, the repeat gives the same result, and Django saves it as an update keyed by bucket + key (FR-A6). After the delete, the repeat finds no object and sends nothing (FR-A4). |
| Image too big for memory | 50 MB object limit before download, and the classifier's 50-megapixel limit. |
