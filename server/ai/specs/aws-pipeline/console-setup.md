# Console setup: Screenshot Classification on AWS

Related: [spec.md](spec.md) · [design.md](design.md) · [tasks.md](tasks.md)

This guide sets up the whole pipeline by clicking through the AWS Console. Nothing is installed
on your computer. It is the record of how the pipeline is set up (design §6): if you change a
setting in the Console, change it here first.

> **Partly out of date (2026-10-13).** Results now go to a results queue that Django fetches
> from, not to a callback (design §2.2). Sections 0 to 4 and 6 are unaffected. Sections 5
> (secret), 7 (role), 8 (recorder), 9 (Lambda settings), 10 (its check), 11 (alarm), 12 (first
> test), and 13 (removal) still describe the callback and are rewritten in task A-20. Stop after
> §4 until then.

Do the sections in order. Each one ends with a **Check**. Send a screenshot of the check before
moving on, so mistakes are caught early rather than at the end.

**Never put the callback token in a screenshot or a chat.** It appears in three places: the
CloudShell output in §5, the Secrets Manager "Retrieve secret value" view, and the recorder
Lambda's environment variables in §8. Do not screenshot those three screens.

## 0. Before you start

**Region.** Work in **US East (N. Virginia) `us-east-1`** for every section. The region is shown
at the top right of the Console. Lambda can only use an image, queue, and bucket in its own
region, so a section done in the wrong region will not connect to the others.

**Your account ID.** Click your user name at the top right; the 12-digit account ID is in the
menu. Wherever this guide says `ACCOUNT_ID`, type those 12 digits **without dashes**.

**Names used in this guide.** Use them exactly, because later sections look them up by name.

| What | Name |
|---|---|
| Budget | `oversee-dev-monthly` |
| ECR repository (stores the image) | `oversee-classifier` |
| Build source bucket (holds the code zip) | `oversee-build-source-ACCOUNT_ID` |
| CodeBuild project (builds the image) | `oversee-classifier-image` |
| S3 bucket | `oversee-screenshots-ACCOUNT_ID` |
| Secret (callback token) | `oversee/classifier/callback-token` |
| SQS queue | `oversee-classifier-queue` |
| IAM role for the classifier | `oversee-classifier-lambda-role` |
| Recorder Lambda (stands in for Django while testing) | `oversee-callback-recorder` |
| Classifier Lambda | `oversee-classifier` |
| Bucket notification | `classify-originals` |
| Alarm | `oversee-classifier-stuck-messages` |
| Alarm email topic | `oversee-classifier-alerts` |

**Cost.** While nothing is being classified, the setup costs about $1 a month: the image in ECR
(about $0.30), the secret ($0.40), and the alarm ($0.10). Each image build costs about $0.25.
Classifying is estimated in design §8. The budget in §1 warns you before any of this grows.

**Permissions.** If a screen says "access denied" or "not authorized", stop and send a
screenshot. Your sign-in may lack a permission, and the fix depends on which one.

## 1. Budget alarm (task A-03)

Do this first, so you are warned by email if anything costs more than expected.

1. In the search bar at the top, type **Budgets** and open **Billing and Cost Management →
   Budgets**.
2. Click **Create budget**.
3. Choose **Use a template (simplified)** and the template **Monthly cost budget**.
4. Budget name: `oversee-dev-monthly`. Budgeted amount: `20` (USD).
5. Email recipients: your email address.
6. Click **Create budget**.

If the page says you have no access to billing, the account's root user must turn on **IAM
user and role access to Billing information** under **Account** settings, or create the budget
for you.

**Check:** the budget list shows `oversee-dev-monthly` with an amount of $20.00.

## 2. Image repository (ECR)

ECR stores the container image that the Lambda runs.

1. Search **ECR** and open **Elastic Container Registry**.
2. In the left menu, under **Private registry**, click **Repositories**, then **Create
   repository**.
3. Repository name: `oversee-classifier`. Leave image tag mutability as **Mutable** and
   encryption as **AES-256**.
4. Click **Create**.
5. Open the repository. Click **Lifecycle policy** (left menu or **Actions**), then **Create
   rule**: rule priority `1`, description `keep the last 3 images`, image status **Any**, match
   criteria **Image count more than** `3`. Save. Old images are then deleted by themselves, so
   storage stays at about 3 images.
6. Copy the repository **URI**. It looks like
   `ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com/oversee-classifier`. You need it in §3.

**Check:** the repository list shows `oversee-classifier` with its URI.

## 3. Image build (CodeBuild, tasks A-09 and A-10)

CodeBuild builds the image from a zip of the code that you upload to S3, checks it, and puts
it in ECR.

Make the zip on your computer. Commit your changes first, because the zip holds only committed
files. That also keeps the virtual environment and any eval screenshots out of it. In a terminal
at the repository root (the `oversee` folder), run:

```
git archive --format=zip -o oversee-ai-source.zip HEAD server/ai
```

The zip keeps the `server/ai/...` folders inside it, which the buildspec expects. It is about
150 KB. Note the commit id (`git log -1 --format=%h`): the image is tagged with the build
number, not the commit, so write down which commit each build number came from.

Create a bucket for the zip:

1. Search **S3** and open it. Click **Create bucket**.
2. Bucket type **General purpose**, name `oversee-build-source-ACCOUNT_ID`. Leave **Block all
   public access** ticked and the default encryption as it is. Click **Create bucket**.
3. Open the bucket and click **Upload → Add files**, choose `oversee-ai-source.zip`, and click
   **Upload**.

Create the build project:

4. Search **CodeBuild** and open it. Click **Create project**.
5. **Project name:** `oversee-classifier-image`. Project type: **Default project**.
6. **Source:**
   - Source provider: **Amazon S3**.
   - Bucket: `oversee-build-source-ACCOUNT_ID`.
   - S3 object key or S3 folder: `oversee-ai-source.zip`.
7. **Environment:**
   - Provisioning model: **On-demand**. Environment image: **Managed image**.
   - Compute: **EC2**. Operating system: **Amazon Linux**. Runtime: **Standard**.
   - Image: **aws/codebuild/amazonlinux-x86_64-standard:5.0**, image version: latest.
   - Service role: **New service role**. Check that the suggested name is
     `codebuild-oversee-classifier-image-service-role`. The name is filled in from the project
     name and is not updated if you change the project name afterwards, so fix it by hand if it
     shows an older name.
   - Open **Additional configuration**:
     - Tick **Privileged** ("Enable this flag if you want to build Docker images"). The build
       fails without it.
     - Timeout: `1` hour.
     - Compute: **7 GB memory, 4 vCPUs**. The check in the build loads the model, which needs
       more than the 3 GB of the smallest size.
     - Environment variables: add one. Name `ECR_REPOSITORY_URI`, value the URI from §2, type
       **Plaintext**.
8. **Buildspec:** choose **Use a buildspec file**. Buildspec name:
   `server/ai/aws/buildspec.yml`.
9. **Artifacts:** **No artifacts**. **Logs:** leave **CloudWatch logs** ticked.
10. Click **Create build project**.

Give the build permission to read the zip and push to the repository. The policy CodeBuild
creates for the role only allows S3 buckets named `codepipeline-us-east-1-*`, so without the
first policy below the build stops in `DOWNLOAD_SOURCE` with "access denied":

11. Search **IAM**, open **Roles**, and open `codebuild-oversee-classifier-image-service-role`.
12. Click **Add permissions → Create inline policy**, choose **JSON**, replace everything with
   the policy below (put your account ID in), and click **Next**.

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Sid": "EcrLogin",
         "Effect": "Allow",
         "Action": "ecr:GetAuthorizationToken",
         "Resource": "*"
       },
       {
         "Sid": "PushImage",
         "Effect": "Allow",
         "Action": [
           "ecr:BatchCheckLayerAvailability",
           "ecr:InitiateLayerUpload",
           "ecr:UploadLayerPart",
           "ecr:CompleteLayerUpload",
           "ecr:PutImage",
           "ecr:BatchGetImage"
         ],
         "Resource": "arn:aws:ecr:us-east-1:ACCOUNT_ID:repository/oversee-classifier"
       }
     ]
   }
   ```

13. Policy name: `push-oversee-classifier-image`. Click **Create policy**.
14. On the same role, click **Add permissions → Create inline policy** again, choose **JSON**,
    replace everything with the policy below (put your account ID in), and click **Next**.

    ```json
    {
      "Version": "2012-10-17",
      "Statement": [
        {
          "Sid": "ReadBuildSource",
          "Effect": "Allow",
          "Action": ["s3:GetObject", "s3:GetObjectVersion"],
          "Resource": "arn:aws:s3:::oversee-build-source-ACCOUNT_ID/oversee-ai-source.zip"
        },
        {
          "Sid": "FindBuildSourceBucket",
          "Effect": "Allow",
          "Action": ["s3:GetBucketLocation", "s3:GetBucketAcl"],
          "Resource": "arn:aws:s3:::oversee-build-source-ACCOUNT_ID"
        }
      ]
    }
    ```

15. Policy name: `read-oversee-build-source`. Click **Create policy**. The role's
    **Permissions** tab now lists three policies: the `CodeBuildBasePolicy-…` one and these two.

Run the first build:

16. Back in CodeBuild, open `oversee-classifier-image` and click **Start build**. It took about
    3 minutes on 2026-10-13. If it fails, the **Phase details** tab shows the failed phase and
    its message.

To build again after a code change, commit, make a new zip with the same command, upload it to
the same bucket under the same name (it replaces the old one), and click **Start build**.

**Check:** the build status is **Succeeded**. In the **Build logs** tab, near the end, there is
a line starting `image size:` and a line `container check passed`. In ECR, the
`oversee-classifier` repository has the image, tagged `build-` and the build number (also
printed in the log as `image tag:`). The first image was `build-4`, 1,920 MB as shown in ECR.
Send the end of the build log and the ECR image list.

If the build fails, send the last 50 lines of the build log.

## 4. Screenshot bucket (S3)

This is a test bucket for this pipeline. The main project does not write to S3 yet (spec §10,
decision 1).

1. Search **S3**, click **Create bucket**.
2. Bucket type: **General purpose**. Bucket name: `oversee-screenshots-ACCOUNT_ID`.
3. Object Ownership: **ACLs disabled**.
4. Block Public Access: keep **Block all public access** ticked.
5. Bucket Versioning: **Disable**. With versioning on, deleted screenshots would survive as old
   versions, which breaks retention (constitution P4).
6. Default encryption: **SSE-S3**, Bucket Key **Enable**.
7. Click **Create bucket**.
8. Open the bucket, click **Create folder**, name it `assets`, and create it.

**Check:** the bucket exists, its **Permissions** tab shows "Block all public access: On", and
its **Properties** tab shows versioning **Disabled**.

## 5. Callback token (Secrets Manager)

The classifier sends this token with every result, and Django (for now, the recorder) refuses
results without it.

1. Click the **CloudShell** icon (`>_`) to the right of the search bar. A terminal opens at the
   bottom of the page.
2. Type this and press Enter:

   ```bash
   openssl rand -hex 32
   ```

3. It prints 64 letters and digits. That is the token. Keep the CloudShell tab open; you paste
   the token twice (here and in §8). Do not screenshot it.
4. Search **Secrets Manager**, click **Store a new secret**.
5. Secret type: **Other type of secret**. Click the **Plaintext** tab, delete what is there, and
   paste only the token (no quotes, no braces).
6. Encryption key: **aws/secretsmanager**. Click **Next**.
7. Secret name: `oversee/classifier/callback-token`. Click **Next**.
8. Leave rotation off. Click **Next**, then **Store**.
9. Open the secret and copy its **Secret ARN**. You need it in §7 and §9.

**Check:** a screenshot of the secret's **Overview** with the name and ARN (the value stays
hidden there; do not click **Retrieve secret value**).

## 6. Queue (SQS)

1. Search **SQS**, click **Create queue**.
2. Type: **Standard**. Name: `oversee-classifier-queue`.
3. Configuration:
   - Visibility timeout: `6` **Minutes** (six times the Lambda's 1-minute timeout).
   - Message retention period: `4` **Days**.
   - Delivery delay: `0`. Leave the rest as it is.
4. Encryption: **Enabled**, key type **Amazon SQS key (SSE-SQS)**.
5. Access policy: choose **Advanced** and replace the JSON with the policy below. Replace
   `ACCOUNT_ID` in all four places. It lets your account manage the queue and lets only your
   bucket send messages to it.

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Sid": "OwnerAccess",
         "Effect": "Allow",
         "Principal": { "AWS": "arn:aws:iam::ACCOUNT_ID:root" },
         "Action": "SQS:*",
         "Resource": "arn:aws:sqs:us-east-1:ACCOUNT_ID:oversee-classifier-queue"
       },
       {
         "Sid": "AllowBucketNotifications",
         "Effect": "Allow",
         "Principal": { "Service": "s3.amazonaws.com" },
         "Action": "SQS:SendMessage",
         "Resource": "arn:aws:sqs:us-east-1:ACCOUNT_ID:oversee-classifier-queue",
         "Condition": {
           "ArnLike": { "aws:SourceArn": "arn:aws:s3:::oversee-screenshots-ACCOUNT_ID" },
           "StringEquals": { "aws:SourceAccount": "ACCOUNT_ID" }
         }
       }
     ]
   }
   ```

6. Redrive allow policy: **Disabled**. Dead-letter queue: **Disabled**. There is no
   dead-letter queue by decision (spec FR-A5).
7. Click **Create queue**. Copy the queue's **ARN** from its **Details**; you need it in §7.

**Check:** the queue's **Details** show visibility timeout 6 minutes, retention 4 days,
encryption SSE-SQS, and no dead-letter queue.

## 7. Classifier role (IAM)

The classifier Lambda runs with this role. It may only do what design §5 lists.

1. Search **IAM**, open **Roles**, click **Create role**.
2. Trusted entity type: **AWS service**. Use case: **Lambda**. Click **Next**.
3. Search for and tick **AWSLambdaBasicExecutionRole** (lets it write its own logs). Click
   **Next**.
4. Role name: `oversee-classifier-lambda-role`. Click **Create role**.
5. Open the role, click **Add permissions → Create inline policy**, choose **JSON**, and paste
   the policy below. Replace `ACCOUNT_ID` (three places), `SECRET_ARN` (the ARN from §5), and
   `QUEUE_ARN` (the ARN from §6). Click **Next**.

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Sid": "ReadOriginals",
         "Effect": "Allow",
         "Action": "s3:GetObject",
         "Resource": "arn:aws:s3:::oversee-screenshots-ACCOUNT_ID/assets/*"
       },
       {
         "Sid": "ListSoMissingObjectsAreNoSuchKey",
         "Effect": "Allow",
         "Action": "s3:ListBucket",
         "Resource": "arn:aws:s3:::oversee-screenshots-ACCOUNT_ID"
       },
       {
         "Sid": "ReadCallbackToken",
         "Effect": "Allow",
         "Action": "secretsmanager:GetSecretValue",
         "Resource": "SECRET_ARN"
       },
       {
         "Sid": "UseQueue",
         "Effect": "Allow",
         "Action": ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"],
         "Resource": "QUEUE_ARN"
       }
     ]
   }
   ```

6. Policy name: `oversee-classifier-access`. Click **Create policy**.

**Check:** the role's **Permissions** tab lists `AWSLambdaBasicExecutionRole` and
`oversee-classifier-access`, and nothing else.

## 8. Recorder Lambda (stands in for Django)

Django's endpoint does not exist yet (task A-15). Until it does, this small Lambda receives the
results, checks the token, and writes what it got to its log, so you can see the pipeline work.
Delete it when Django's endpoint is ready (§13).

1. Search **Lambda**, click **Create function**.
2. **Author from scratch**. Function name: `oversee-callback-recorder`. Runtime: **Python
   3.12**. Architecture: **x86_64**. Leave the default execution role ("Create a new role with
   basic Lambda permissions"). Click **Create function**.
3. In the **Code** tab, open `lambda_function.py`, replace everything with the code below, and
   click **Deploy**.

   ```python
   import base64
   import json
   import logging
   import os

   logger = logging.getLogger()
   logger.setLevel(logging.INFO)


   def lambda_handler(event, context):
       headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
       if headers.get("authorization") != "Bearer " + os.environ["EXPECTED_TOKEN"]:
           logger.info("REJECTED: wrong or missing token")
           return {"statusCode": 401, "body": "bad token"}
       body = event.get("body") or ""
       if event.get("isBase64Encoded"):
           body = base64.b64decode(body).decode("utf-8")
       data = json.loads(body)
       # Test images only, so logging the key is fine here. The classifier itself never logs it.
       shown = {k: data.get(k) for k in ("key", "status", "top", "error")}
       logger.info("CALLBACK %s", json.dumps(shown))
       return {"statusCode": 200, "body": "ok"}
   ```

4. **Configuration → Environment variables → Edit → Add environment variable.** Key
   `EXPECTED_TOKEN`, value the token from §5. **Save.** Do not screenshot this screen.
5. **Configuration → Function URL → Create function URL.** Auth type: **NONE**. **Save.** The
   URL is public, but it refuses anything without the token.
6. Copy the **Function URL**. You need it in §9.

**Check:** a screenshot of the function's **Function URL** panel.

## 9. Classifier Lambda and its trigger

1. In **Lambda**, click **Create function**.
2. Choose **Container image**. Function name: `oversee-classifier`.
3. Container image URI: click **Browse images**, pick the repository `oversee-classifier` and
   the image built in §3, and click **Select image**.
4. Architecture: **x86_64**.
5. Open **Change default execution role**, choose **Use an existing role**, and pick
   `oversee-classifier-lambda-role`.
6. Click **Create function**.
7. **Configuration → General configuration → Edit:**
   - Memory: `4096` MB.
   - Ephemeral storage: `512` MB.
   - Timeout: `1` min `0` sec.
   - **Save.** If the Console does not allow more than 3008 MB (new accounts sometimes have
     this limit), use `3008` and tell me.
8. **Configuration → Environment variables → Edit**, add three:
   - `CALLBACK_URL`: the Function URL from §8.
   - `CALLBACK_SECRET_ARN`: the secret ARN from §5.
   - `ORIGINALS_PREFIX`: `assets/`
   - **Save.**
9. In **Function overview**, click **Add trigger**:
   - Source: **SQS**. SQS queue: `oversee-classifier-queue`.
   - Tick **Activate trigger**.
   - Batch size: `1`. Batch window: `0`.
   - Maximum concurrency: `5`.
   - Under **Additional settings**, tick **Report batch item failures**.
   - Click **Add**.

**Check:** screenshots of **General configuration**, **Environment variables** (this one holds
no secret, only the ARN), and **Triggers** showing the queue as **Enabled** with batch size 1
and maximum concurrency 5.

## 10. Bucket notification

This connects the bucket to the queue. Do it after §9, so the first messages have somewhere to
go.

1. Open **S3**, the bucket `oversee-screenshots-ACCOUNT_ID`, tab **Properties**.
2. Under **Event notifications**, click **Create event notification**.
3. Event name: `classify-originals`. Prefix: `assets/`. Suffix: leave empty. (S3 allows one
   suffix per notification; the Lambda skips non-image files itself, design §6.)
4. Event types: tick **All object create events**.
5. Destination: **SQS queue**, **Choose from your SQS queues**, `oversee-classifier-queue`.
6. Click **Save changes**.

If S3 says **Unable to validate the following destination configurations**, the queue policy
in §6 has a wrong account ID or bucket name.

**Check:** the notification is listed with prefix `assets/`. S3 has also sent a test message to
the queue; the classifier skips it, so the recorder's log stays empty.

## 11. Stuck-message alarm (CloudWatch)

There is no dead-letter queue, so this alarm is how a lasting failure gets noticed (FR-A5).

1. Search **CloudWatch**. Open **Alarms → All alarms**, click **Create alarm**.
2. Click **Select metric → SQS → Queue Metrics**, find `oversee-classifier-queue`, tick
   **ApproximateAgeOfOldestMessage**, click **Select metric**.
3. Statistic: **Maximum**. Period: **5 minutes**.
4. Threshold type: **Static**. Whenever the value is **Greater** than `3600` (seconds, so one
   hour).
5. Under **Additional configuration**: datapoints to alarm `1` out of `1`; missing data
   treatment **Treat missing data as good (not breaching threshold)**. Click **Next**.
6. Notification: alarm state trigger **In alarm**, **Create new topic**, topic name
   `oversee-classifier-alerts`, your email address. Click **Create topic**, then **Next**.
7. Alarm name: `oversee-classifier-stuck-messages`. Click **Next**, then **Create alarm**.
8. Open the email from AWS Notifications and click **Confirm subscription**. Without this, the
   alarm sends nothing.

**Check:** the alarm is listed (its state may say **Insufficient data** at first, which is
fine) and the topic's subscription shows **Confirmed** under **SNS → Subscriptions**.

## 12. First test

A short smoke test. The full end-to-end checks are task A-13, with drawn test images.

1. Use an image with no personal or company information on it, for example a screenshot of an
   empty Notepad window saved as `.png`.
2. In **S3**, open the bucket, then the `assets/` folder, and click **Upload → Add files**,
   choose the image, and click **Upload**.
3. Wait two or three minutes. The very first run is slow, because Lambda loads the 3 GB image.
4. Open **Lambda → `oversee-callback-recorder` → Monitor → View CloudWatch logs**, and open the
   newest log stream.

**Check:** a line `CALLBACK {"key": "assets/...png", "status": "done", "top": "...", ...}`.
If nothing arrives within ten minutes, open the logs of `oversee-classifier` the same way and
send the newest lines.

## 13. Removing everything

In this order, so nothing is left waiting on something already deleted. The budget from §1 is
kept.

1. **S3** → bucket → **Properties** → **Event notifications**: delete `classify-originals`.
2. **Lambda**: delete `oversee-classifier` (its trigger goes with it) and
   `oversee-callback-recorder` (its Function URL goes with it).
3. **SQS**: delete `oversee-classifier-queue`.
4. **CloudWatch → Alarms**: delete `oversee-classifier-stuck-messages`. **SNS → Topics**:
   delete `oversee-classifier-alerts`.
5. **Secrets Manager**: open the secret, **Actions → Delete secret**, waiting period `7` days
   (the shortest AWS allows).
6. **IAM → Roles**: delete `oversee-classifier-lambda-role`,
   `codebuild-oversee-classifier-image-service-role`, and the recorder's role, whose name
   starts with `oversee-callback-recorder-role-`.
7. **CodeBuild**: delete the project `oversee-classifier-image`.
8. **CloudWatch → Log groups**: delete `/aws/codebuild/oversee-classifier-image`,
   `/aws/lambda/oversee-classifier`, and `/aws/lambda/oversee-callback-recorder`.
9. **ECR**: delete the repository `oversee-classifier` (its images go with it).
10. **S3**: for each of the two buckets, `oversee-screenshots-ACCOUNT_ID` and
    `oversee-build-source-ACCOUNT_ID`, select it, click **Empty** and confirm, then **Delete**
    and confirm.

**Check:** searching each service for `oversee` finds nothing, apart from the budget.
