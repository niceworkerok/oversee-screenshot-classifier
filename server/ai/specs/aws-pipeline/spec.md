# Spec: Screenshot Classification on AWS (S3 + Lambda)

Status: Draft
Owner: engineering@tickerdb.com
Related: [design.md](design.md) · [tasks.md](tasks.md) ·
[classifier spec](../screenshot-classifier/spec.md)

## 1. Summary

When a screenshot is saved to an S3 bucket, AWS starts a Lambda function by itself. The Lambda
reads the image, scores it with the `screen_classifier` package, and sends the result to the
Django app.

```
screenshot saved in S3  ──►  Lambda runs screen_classifier  ──►  Django saves the scores
```

The scores are the same JSON the package already returns:

```json
{
  "scores": { "code": 0.2, "doc": 0.6, "chat": 0.05, "email": 0.0, "web": 0.13, "other": 0.02 },
  "top": "doc"
}
```

This replaces the database worker loop in the classifier design (§5, `classify_worker`). The
classifier package itself does not change.

## 2. Goals

- G1. Classify every new screenshot automatically, with no server process to keep running.
- G2. Scale up and down by itself. When no screenshots arrive, nothing runs and nothing costs
  money except storage.
- G3. Never lose a screenshot's classification because of a short failure (network, AWS
  hiccup, a busy Django server). Keep retrying while the queue holds the message, and raise an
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
- Re-classifying old screenshots in bulk. It can be added later as its own requirement.
- Moving the Django app itself to AWS.
- How the screenshot gets into S3. That belongs to the main project (see §10, decision 1).

## 4. How it works, step by step

1. A screenshot is saved in the screenshot bucket under the originals prefix (for example
   `assets/`). Thumbnails and previews use other prefixes and are ignored.
2. S3 sends an "object created" event to an SQS queue.
3. The queue starts the Lambda function with the event.
4. The Lambda reads the image from S3 into memory and calls `screen_classifier.classify()`.
5. The Lambda sends the result to the Django app's classification endpoint over HTTPS.
6. Django saves the scores on the matching image.
7. If something fails for a short-lived reason, the message goes back to the queue and is tried
   again later. It keeps being retried until the queue's retention period ends, then SQS
   deletes it. An alarm fires when a message has been waiting too long.
8. If the image itself is bad (broken, empty, too large) or no longer exists in S3, retrying
   cannot help. The Lambda tells Django the image failed and does not retry.

## 5. Input

An S3 "object created" event, delivered through SQS. It names the bucket and the object key.

- Only keys under the configured prefix with an image suffix (`.png`, `.jpg`, `.jpeg`, `.webp`,
  `.bmp`) are classified. Others are skipped without an error.
- Image formats and limits are the classifier's: PNG, JPEG, WEBP, BMP; at most 50 megapixels.
- Objects larger than 50 MB are refused before download, as a bad image.

## 6. Output: the callback to Django

The Lambda sends one `POST` request per image to the Django endpoint
`/internal/classifications` (exact path decided with the main project).

Success:

```json
{
  "bucket": "oversee-screenshots",
  "key": "assets/ab/cd/abcd1234....png",
  "status": "done",
  "scores": { "code": 0.2, "doc": 0.6, "chat": 0.05, "email": 0.0, "web": 0.13, "other": 0.02 },
  "top": "doc"
}
```

Bad image:

```json
{
  "bucket": "oversee-screenshots",
  "key": "assets/ab/cd/abcd1234....png",
  "status": "failed",
  "error": "cannot read the image: ..."
}
```

Rules:

- `scores` and `top` follow the classifier spec §6 exactly.
- Sending the same callback twice must be safe. Django saves it as an update, not a second row.
- The request carries a secret token. Django refuses requests without it.

## 7. Functional requirements

- **FR-A1 Trigger.** Each new image under the originals prefix is classified, without anyone
  starting it.
- **FR-A2 Classify.** The Lambda reads the image into memory and scores it with
  `screen_classifier.classify()`. The result format is unchanged.
- **FR-A3 Report.** The result is sent to Django in the format of §6, over HTTPS, with the
  secret token.
- **FR-A4 Bad images.** A bad image (classifier `InvalidImageError`, or over 50 MB) or a missing
  object (S3 `NoSuchKey`, for example deleted by retention before it was classified) is reported
  to Django as `failed` and is not retried.
- **FR-A5 Retries.** Any other failure (other S3 errors, network, Django error, timeout) is retried
  until the queue's retention period ends (4 days). After that, SQS deletes the message and that
  image is not classified. There is no dead-letter queue. An alarm is raised when the oldest
  message in the queue has waited longer than a set time, so a lasting failure is noticed before
  messages expire.
- **FR-A6 Duplicates.** S3 can deliver the same event more than once. A duplicate gives the same
  result and does no harm.
- **FR-A7 Ignore other objects.** Thumbnails, previews, and non-image files never start a
  classification, and the Lambda never writes to the bucket, so it cannot trigger itself.
- **FR-A8 Concurrency cap.** The number of Lambda copies running at the same time has a
  configurable maximum (default 5), so a burst of uploads cannot overload Django or the bill.
- **FR-A9 Offline model.** The model is inside the Lambda's container image. The Lambda never
  downloads it from Hugging Face.
- **FR-A10 Settings.** Prefix, callback URL, secret name, concurrency cap, memory, and the
  classifier config are set in the Lambda's configuration and its trigger, not in code.
- **FR-A11 Guided setup.** The bucket notification, queue, Lambda, permissions, secret, and
  alarm are created in the AWS Console by following [console-setup.md](console-setup.md), which
  gives every value to enter and how to remove each piece. The container image is built and
  checked by AWS CodeBuild from a build file in this repository, not on the developer's machine.

## 8. Non-functional requirements

- **NFR-A1 Speed (warm).** With the Lambda already warm, a screenshot has its scores in Django
  within 30 s of being saved in S3, for 95% of screenshots.
- **NFR-A2 Speed (cold start).** A cold start (first run, or after a quiet period) may add up to
  60 s. Classification is background work, so no "always warm" setting is used in the PoC.
- **NFR-A3 Memory.** The Lambda's memory setting is enough for the model's loading peak (about
  2.2 GB, see the classifier's `eval/RESULTS.md`) with room to spare.
- **NFR-A4 Privacy.** Images are read into memory only. They are never written to `/tmp`, never
  logged, and never sent anywhere except the classifier and, as scores, to Django.
- **NFR-A5 Logs.** Logs never contain an object key, image path, token, or secret (main spec
  NFR-8). They may contain the SQS message id, the S3 ETag, the status, and timings.
- **NFR-A6 Security.** Least privilege: the Lambda can only read objects under the originals
  prefix, read its own secret, and use its own queue. The bucket and queue are encrypted. The
  callback uses HTTPS only.
- **NFR-A7 Same results as local.** The Lambda uses the pinned model revision, so it gives the
  same scores as running the package on a laptop, within rounding.
- **NFR-A8 Cost visibility.** The monthly cost for the PoC load (20 devices × 2 displays, one
  capture per 30 s, 8 hours a day) is estimated before launch and measured after.
- **NFR-A9 Watchable.** CloudWatch shows how many images were classified, failed, and retried,
  and how long each took. An alarm fires when the oldest message in the queue has waited
  longer than a set time (FR-A5).

## 9. Acceptance criteria

- **AC-A1** In a development AWS account, uploading one image of each category to the bucket
  produces a correct callback for each, checked with a test endpoint.
- **AC-A2** Uploading a broken image produces one `failed` callback and no retries.
- **AC-A3** With the callback endpoint turned off, a message is retried and stays in the queue,
  and the waiting-too-long alarm fires once its threshold passes.
- **AC-A4** Sending the same S3 event twice produces the same result both times.
- **AC-A5** Uploading a thumbnail, a preview, or a `.txt` file starts no classification.
- **AC-A6** 100 uploads at once are all classified, with no more than the concurrency cap running
  at the same time, and NFR-A1 is met for warm runs.
- **AC-A7** Following [console-setup.md](console-setup.md) in an empty account section creates a
  working pipeline, and following its removal section deletes everything again (the budget is
  kept).

## 10. Decisions to confirm

1. **Who writes the screenshot to S3?** The main design keeps uploads going through Django
   (chunked upload, checks, then `BlobStore`). Its §12 plans S3 behind `BlobStore`.
   **Proposed:** Django writes to S3 through `BlobStore`, as planned. Agents do not upload to S3
   directly. This pipeline works the same either way, because it only listens to the bucket.
   If agents should upload directly, that is a change to the main spec and design.
2. **How do results reach Django?** **Proposed:** an HTTPS callback to a Django endpoint (§6).
   Other options are in design §2.
3. **Where is the result stored?** **Proposed:** on `ImageAsset` (the stored image), not on each
   `Screenshot`. Identical frames share one `ImageAsset`, so each image is classified only once.
   This is for the main project to decide.
4. **AWS region.** Proposed: the region the Django app and bucket already use.
5. **Main spec requirement and disclosure.** The main `specs/spec.md` needs a requirement for
   screenshot classification, and the disclosure shown to monitored people should mention it
   (constitution P1, P4). This is being handled in the main project.
