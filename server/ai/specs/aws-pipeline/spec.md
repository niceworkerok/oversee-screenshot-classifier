# Spec: Screenshot Classification on AWS (S3 + Lambda)

Status: Draft
Owner: engineering@tickerdb.com
Related: [design.md](design.md) · [tasks.md](tasks.md) ·
[classifier spec](../screenshot-classifier/spec.md)

## 1. Summary

When a screenshot is saved to an S3 bucket, AWS starts a Lambda function by itself. The Lambda
reads the image, scores it with the `screen_classifier` package, puts the result in a results
queue, and then deletes the image from S3. An EventBridge Pipe takes each result from that queue
and posts it over HTTPS to an endpoint on the deployed Django app, which saves it.

```
screenshot saved in S3  ──►  Lambda runs screen_classifier  ──►  results queue  ──►  EventBridge Pipe  ──►  Django endpoint saves
                             then deletes the S3 copy
```

Changed 2026-10-17: until then Django ran in a private network and was to fetch results from
the queue itself. Django is now deployed with a public HTTPS address, so results are pushed to
it instead, and Django runs no extra process (§10, decision 2).

The S3 copy exists only to be classified. Django keeps its own copy of every screenshot, so
deleting the S3 one loses nothing, and the bucket holds only the screenshots still waiting
(FR-A13).

The scores are the same ones the package already returns; the result message carries them
without the package's `top` field, which Django works out itself (§6):

```json
{
  "scores": { "code": 0.2, "doc": 0.6, "chat": 0.05, "email": 0.0, "web": 0.13, "other": 0.02 }
}
```

This replaces the database worker loop in the classifier design (§5, `classify_worker`). The
classifier package itself does not change.

## 2. Goals

- G1. Classify every new screenshot automatically, with no classification server to keep
  running. Django runs no extra process; it only answers one HTTPS endpoint.
- G2. Scale up and down by itself. When no screenshots arrive, nothing runs and nothing costs
  money except storage.
- G3. Never lose a screenshot's classification because of a short failure (network, AWS
  hiccup, Django stopped for a while). Keep retrying while the queue holds the message, and raise an
  alarm when messages are stuck. A failure that lasts longer than the queue's retention period
  loses that classification (there is no dead-letter queue).
- G4. Keep screenshots inside our AWS account and our Django app. They are never sent anywhere
  else.
- G5. Set up the whole thing in the AWS Console by following one click-through guide in this
  repository ([console-setup.md](console-setup.md)), and remove it the same way. No tools need
  to be installed on the developer's machine.

## 3. Non-goals

- Changing the classifier (categories, prompts, model). That stays in the classifier spec.
- A GPU. Lambda has no GPU, and the classifier is built for CPU.
- Reading or storing the text on the screen (no OCR).
- Re-classifying old screenshots in bulk. It can be added later as its own requirement. Because
  the S3 copy is deleted once classified (FR-A13), it would need Django to upload the images again.
- Moving the Django app itself to AWS.
- How the screenshot gets into S3. That belongs to the main project (see §10, decision 1).

## 4. How it works, step by step

1. A screenshot is saved in the screenshot bucket under the originals prefix (for example
   `assets/`). Thumbnails and previews use other prefixes and are ignored.
2. S3 sends an "object created" event to an SQS queue.
3. The queue starts the Lambda function with the event.
4. The Lambda reads the image from S3 into memory and calls `screen_classifier.classify()`.
5. The Lambda puts the result in the results queue, and only then deletes the image from S3.
6. An EventBridge Pipe takes the result from the results queue and posts it to Django's
   results endpoint, with a secret token in a header. Django saves the scores on the matching
   image and answers `2xx`, and only then does the Pipe delete the message. If Django is down
   or answers with a retryable error, the message stays in the queue and is posted again.
7. If something fails for a short-lived reason, the message goes back to the queue and is tried
   again later. It keeps being retried until the queue's retention period ends, then SQS
   deletes it. An alarm fires when a message has been waiting too long.
8. If the image itself is bad (broken, empty, too large), retrying cannot help. The Lambda puts
   a `failed` result in the results queue, deletes the image, and does not retry.
9. If the image no longer exists in S3, the Lambda sends nothing and does not retry. Either it
   already classified and deleted that image (a repeated event), or Django deleted the
   screenshot before it was classified. In both cases there is nothing to report.

## 5. Input

An S3 "object created" event, delivered through SQS. It names the bucket and the object key.

- Only keys under the configured prefix with an image suffix (`.png`, `.jpg`, `.jpeg`, `.webp`,
  `.bmp`) are classified. Others are skipped without an error.
- Image formats and limits are the classifier's: PNG, JPEG, WEBP, BMP; at most 50 megapixels.
- Objects larger than 50 MB are refused before download, as a bad image.

## 6. Output: the result message

The Lambda puts one message per image in the results queue. The message body is JSON.

Success:

```json
{
  "bucket": "oversee-screenshots",
  "key": "assets/ab/cd/abcd1234....png",
  "sha256": "abcd1234...",
  "model": "google/siglip2-base-patch16-naflex@b53b807d3a2d5e2b3911292f2d69e5341cdc064c",
  "classified_at": "2026-10-17T14:03:12Z",
  "status": "done",
  "scores": { "code": 0.2, "doc": 0.6, "chat": 0.05, "email": 0.0, "web": 0.13, "other": 0.02 }
}
```

Bad image:

```json
{
  "bucket": "oversee-screenshots",
  "key": "assets/ab/cd/abcd1234....png",
  "sha256": "abcd1234...",
  "model": "google/siglip2-base-patch16-naflex@b53b807d3a2d5e2b3911292f2d69e5341cdc064c",
  "classified_at": "2026-10-17T14:03:12Z",
  "status": "failed",
  "error": "cannot read the image: ..."
}
```

Rules:

- `scores` follows the classifier spec §6 exactly: one entry per category in config order, four
  decimal places, summing to exactly 1.
- There is no `top` field. Django works out the top category from `scores` as the category with
  the highest score, taking the first in message order on a tie. This can differ from the
  package's own `top` only when two scores are equal after rounding to four places. Removed
  2026-10-17, so the message holds no value Django could find disagreeing with `scores`.
- `sha256` is the SHA-256 of the bytes the Lambda read, in lowercase hex. It is the same
  fingerprint Django uses to identify a stored image, so Django can find the image without
  reading it out of the key. It is `null` only for an object refused as too large, which is never
  downloaded. Added 2026-10-17.
- `model` names the model and its pinned revision as `<model id>@<revision>`, or just the model
  id if no revision is set, so results can be told apart after a model change. It does not
  change when only the prompts change. Added 2026-10-17.
- `classified_at` is when the Lambda finished with the image, in UTC, as ISO 8601 to the second
  with a `Z` (for example `2026-10-17T14:03:12Z`). A result can wait in a queue or be retried,
  so this is the time of the work, not of its arrival. Added 2026-10-17.
- There is no format version field. If the format ever changes incompatibly, new messages add
  `"version": 2`, and a message without `version` is read as today's format.
- The same result can arrive twice (SQS delivers at least once, and S3 events can repeat), when
  the repeat is classified before the first run deletes the image. Django saves it as an update
  matched by `sha256`, not a second row. A repeat that comes after the delete sends nothing
  (FR-A4), so a `failed` result never follows a `done` one for the same image.
- Results wait in the queue for up to 14 days (the SQS maximum) while Django cannot take them.

### 6.1 Delivery to Django

The Pipe posts one result per request:

```
POST https://<django host>/api/v1/classifier/results
Content-Type: application/json
X-Oversee-Token: <the shared secret>

{"result": { ...the message above... }}
```

The message is wrapped in `result`, because a Pipe that passes an SQS body through on its own
strips its quotes and sends invalid JSON (AWS's Pipes input transformation docs). Django's
answer decides what happens to the message:

| Django answers | Meaning | What the Pipe does |
|---|---|---|
| `2xx` | Saved, or the image is unknown to Django (for example deleted since), which is not an error | Deletes the message |
| `401` | Token wrong or missing: a setup mistake on one side | Retries until the message expires, so no result is lost while it is fixed |
| `429` or `5xx`, or no answer within 5 s | Django busy, failing, or down | Retries until the message expires |
| Any other `4xx` (for example `400`) | The message itself is unusable | Does not retry; the result is dropped |

Django must answer within 5 seconds, the API destination's limit, and must treat saving the
same result twice as harmless.

## 7. Functional requirements

- **FR-A1 Trigger.** Each new image under the originals prefix is classified, without anyone
  starting it.
- **FR-A2 Classify.** The Lambda reads the image into memory and scores it with
  `screen_classifier.classify()`. The result format is unchanged.
- **FR-A3 Report.** The result is put in the results queue in the format of §6, and an
  EventBridge Pipe delivers it to Django as in §6.1. The classifier Lambda never calls Django
  itself, so a slow or stopped Django never makes an image be classified again.
- **FR-A4 Bad images and missing objects.** A bad image (classifier `InvalidImageError`, or over
  50 MB) is reported as a `failed` result and is not retried. A missing object (S3 `NoSuchKey`)
  sends no result and is not retried: it was either already classified and deleted (FR-A13), or
  deleted by Django before it was classified. Changed 2026-10-16; until then a missing object
  was reported as `failed`, which a repeated event would have sent after a `done`.
- **FR-A5 Retries.** Any other failure (other S3 errors, network, a failed send to the results
  queue, timeout) is retried until the queue's retention period ends (4 days). After that, SQS
  deletes the message and that image is not classified. There is no dead-letter queue. An alarm is raised when the oldest
  message in the queue has waited longer than a set time, so a lasting failure is noticed before
  messages expire. The results queue has the same kind of alarm, so a Django that is not taking
  results is noticed too.
- **FR-A6 Duplicates.** S3 can deliver the same event more than once. A duplicate either gives
  the same result again (if it runs before the image is deleted) or nothing (if after), and
  does no harm either way.
- **FR-A7 Ignore other objects.** Thumbnails, previews, and non-image files never start a
  classification. The Lambda never adds or changes objects in the bucket; it only deletes
  originals (FR-A13), and a delete is not an "object created" event, so it cannot trigger itself.
- **FR-A8 Concurrency cap.** The number of Lambda copies running at the same time has a
  configurable maximum (default 5), so a burst of uploads cannot run up the bill.
- **FR-A9 Offline model.** The model is inside the Lambda's container image. The Lambda never
  downloads it from Hugging Face.
- **FR-A10 Settings.** Prefix, results queue URL, concurrency cap, memory, and the
  classifier config are set in the Lambda's configuration and its trigger, not in code.
- **FR-A11 Guided setup.** The bucket notification, both queues, Lambda, permissions, the Pipe
  and its connection to Django, and the alarms are created in the AWS Console by following
  [console-setup.md](console-setup.md), which gives every value to enter and how to remove each
  piece. The container image is built and
  checked by AWS CodeBuild from a build file in this repository, not on the developer's machine.
- **FR-A12 Results are pushed to Django.** An EventBridge Pipe posts each result to Django's
  results endpoint as in §6.1, with a shared secret token in the `X-Oversee-Token` header. AWS
  keeps the token in Secrets Manager; it is never in the Lambda, a log, or this repository.
  Django needs no AWS access key for results. The endpoint is built in the main project.
  Changed 2026-10-17 from a fetcher process in Django.
- **FR-A13 Delete after classifying.** Once its result (`done` or `failed`) is in the results
  queue, the Lambda deletes the original from S3. It never deletes before the result is sent, so
  a failed send leaves the image for the retry. A failed delete is logged and not retried,
  because the result is already sent. Anything left behind (a failed delete, or an image whose
  message expired after 4 days of failures) is removed by a bucket lifecycle rule 7 days after
  upload. Added 2026-10-16, so the bucket does not keep every screenshot forever.

## 8. Non-functional requirements

- **NFR-A1 Speed (warm).** With the Lambda already warm, a screenshot has its scores in Django
  within 30 s of being saved in S3, for 95% of screenshots, while Django is up.
- **NFR-A2 Speed (cold start).** A cold start (first run, or after a quiet period) may add up to
  60 s. Classification is background work, so no "always warm" setting is used in the PoC.
- **NFR-A3 Memory.** The Lambda's memory setting is enough for the model's loading peak (about
  2.2 GB, see the classifier's `eval/RESULTS.md`) with room to spare.
- **NFR-A4 Privacy.** Images are read into memory only. They are never written to `/tmp`, never
  logged, and never sent anywhere except the classifier. Only the result message of §6 leaves the
  Lambda, through the encrypted results queue and then over HTTPS to Django.
- **NFR-A5 Logs.** Logs never contain an object key, image path, access key, or secret (main spec
  NFR-8). They may contain the SQS message id, the S3 ETag, the status, and timings.
- **NFR-A6 Security.** Least privilege: the Lambda can only read and delete objects under the
  originals prefix, use its input queue, and send to the results queue. The Pipe can only read
  and delete messages on the results queue and call the one API destination. The bucket and
  both queues are encrypted, all AWS calls use HTTPS, and the delivery to Django uses HTTPS.
- **NFR-A7 Same results as local.** The Lambda uses the pinned model revision, so it gives the
  same scores as running the package on a laptop, within rounding.
- **NFR-A8 Cost visibility.** The monthly cost for the PoC load (20 devices × 2 displays, one
  capture per 30 s, 8 hours a day) is estimated before launch and measured after.
- **NFR-A9 Watchable.** CloudWatch shows how many images were classified, failed, and retried,
  and how long each took. An alarm fires when the oldest message in the queue has waited
  longer than a set time (FR-A5).

## 9. Acceptance criteria

- **AC-A1** In a development AWS account, uploading one image of each category to the bucket
  puts a correct result message for each in the results queue, checked by polling the queue in
  the Console, and each image is gone from the bucket afterwards.
- **AC-A2** Uploading a broken image produces one `failed` result and no retries, and the image
  is gone from the bucket afterwards.
- **AC-A3** With the Lambda unable to send to the results queue (its send permission removed),
  a message is retried and stays in the input queue, and the input queue's alarm fires once its
  threshold passes. With Django unreachable, results stay in the results queue and its alarm
  fires.
- **AC-A4** Sending the same S3 event again after its result arrived produces no second result
  and no retry, because the image is already deleted.
- **AC-A5** Uploading a thumbnail, a preview, or a `.txt` file starts no classification.
- **AC-A6** 100 uploads at once are all classified, with no more than the concurrency cap running
  at the same time, and NFR-A1 is met for warm runs.
- **AC-A7** Following [console-setup.md](console-setup.md) in an empty account section creates a
  working pipeline, and following its removal section deletes everything again (the budget is
  kept). The bucket has the lifecycle rule of FR-A13.
- **AC-A8** With Django deployed, a result reaches Django's endpoint as in §6.1 and is saved,
  and the results queue is empty afterwards. With the token changed on one side, results stay
  in the queue, and they are delivered once the tokens match again.

## 10. Decisions to confirm

1. **Who writes the screenshot to S3?** The main design keeps uploads going through Django
   (chunked upload, checks, then `BlobStore`). Its §12 plans S3 behind `BlobStore`.
   **Proposed:** Django writes to S3 through `BlobStore`, as planned. Agents do not upload to S3
   directly. This pipeline works the same either way, because it only listens to the bucket.
   If agents should upload directly, that is a change to the main spec and design.
2. **How do results reach Django?** **Decided (2026-10-17):** through the results queue and an
   EventBridge Pipe that posts each result to a Django endpoint (§6.1). Django is being deployed
   with a public HTTPS address, so it can be called, and a Pipe means Django runs no fetcher.
   The earlier decision (2026-10-13), a fetcher in Django reading the queue, was made while
   Django was in a private network that AWS could not reach. The other options are in design
   §2.2.
3. **Where is the result stored?** **Proposed:** on `ImageAsset` (the stored image), not on each
   `Screenshot`. Identical frames share one `ImageAsset`, so each image is classified only once.
   This is for the main project to decide.
4. **AWS region.** Proposed: the region the Django app and bucket already use.
5. **Main spec requirement and disclosure.** The main `specs/spec.md` needs a requirement for
   screenshot classification, and the disclosure shown to monitored people should mention it
   (constitution P1, P4). This is being handled in the main project.
