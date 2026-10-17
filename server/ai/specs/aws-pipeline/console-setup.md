# Console setup: Screenshot Classification on AWS

Related: [spec.md](spec.md) · [design.md](design.md) · [tasks.md](tasks.md)

This guide sets up the whole pipeline by clicking through the AWS Console. Nothing is installed
on your computer. It is the record of how the pipeline is set up (design §6): if you change a
setting in the Console, change it here first.

Do the sections in order. Each one ends with a **Check**. Send a screenshot of the check before
moving on, so mistakes are caught early rather than at the end.

**Never put the token for Django in a screenshot or a chat.** It is typed in once, in §8. Do
not screenshot that screen. Screenshots elsewhere show your account ID,
which is fine to send here but should not be committed to the repository.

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
| Screenshot bucket | `oversee-screenshots-ACCOUNT_ID` |
| Results queue (the Pipe delivers from it) | `oversee-classifier-results` |
| Input queue (S3 events) | `oversee-classifier-queue` |
| IAM role for the classifier | `oversee-classifier-lambda-role` |
| Connection to Django (holds the token) | `oversee-django` |
| API destination (Django's results URL) | `oversee-django-results` |
| Pipe from the results queue to Django | `oversee-results-to-django` |
| Classifier Lambda | `oversee-classifier` |
| Bucket notification | `classify-originals` |
| Alarm on the input queue | `oversee-classifier-stuck-messages` |
| Alarm on the results queue | `oversee-classifier-stuck-results` |
| Alarm email topic | `oversee-classifier-alerts` |

**Cost.** While nothing is being classified, the setup costs well under $1 a month: the images
in ECR (about $0.20 each, at most three kept) and the two alarms ($0.10 each). The queues are
inside SQS's free tier. Each image build costs a few cents.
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

The lifecycle rule. The classifier deletes each screenshot once its result is sent (spec
FR-A13); this rule removes anything it left behind. If your bucket already exists, do only
these steps.

9. In the bucket, open the **Management** tab and click **Create lifecycle rule**.
10. Lifecycle rule name: `expire-leftover-originals`. Rule scope: **Limit the scope of this
    rule using one or more filters**, Prefix `assets/`.
11. Lifecycle rule actions: tick **Expire current versions of objects** only.
12. Days after object creation: `7`. Click **Create rule**.

**Check:** the bucket exists, its **Permissions** tab shows "Block all public access: On", its
**Properties** tab shows versioning **Disabled**, and its **Management** tab lists
`expire-leftover-originals` as **Enabled** with prefix `assets/`.

## 5. Results queue (SQS)

The classifier puts every result here, and the Pipe in §8 delivers each one to Django
(design §4).

1. Search **SQS**, click **Create queue**.
2. Type: **Standard**. Name: `oversee-classifier-results`.
3. Configuration:
   - Visibility timeout: `60` **Seconds**.
   - Message retention period: `14` **Days** (the maximum, so results survive a long stop of
     Django).
   - Delivery delay: `0`.
   - Receive message wait time: `20` **Seconds** (long polling, so an idle queue costs almost
     nothing).
4. Encryption: **Enabled**, key type **Amazon SQS key (SSE-SQS)**.
5. Access policy: leave **Basic** with "Only the queue owner" for both senders and receivers.
   The classifier role (§7) and the Pipe's role (§8) get their rights from IAM instead.
6. Redrive allow policy: **Disabled**. Dead-letter queue: **Disabled** (design §4).
7. Click **Create queue**. From its **Details**, copy the **ARN** (you need it in §7) and the
   **URL** (you need it in §9).

**Check:** the queue's **Details** show visibility timeout 1 minute, retention 14 days, receive
message wait time 20 seconds, encryption SSE-SQS, and no dead-letter queue.

## 6. Input queue (SQS)

1. Search **SQS**, click **Create queue**.
2. Type: **Standard**. Name: `oversee-classifier-queue`.
3. Configuration:
   - Visibility timeout: `6` **Minutes**. Check the unit says Minutes, not Seconds. It must be
     longer than the Lambda's 5-minute timeout (§9), or Lambda refuses the trigger and a message
     would be handed out again while it is still being classified.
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
   the policy below. Replace `ACCOUNT_ID` (two places), `INPUT_QUEUE_ARN` (the ARN from §6),
   and `RESULTS_QUEUE_ARN` (the ARN from §5). Click **Next**.

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Sid": "ReadAndDeleteOriginals",
         "Effect": "Allow",
         "Action": ["s3:GetObject", "s3:DeleteObject"],
         "Resource": "arn:aws:s3:::oversee-screenshots-ACCOUNT_ID/assets/*"
       },
       {
         "Sid": "ListSoMissingObjectsAreNoSuchKey",
         "Effect": "Allow",
         "Action": "s3:ListBucket",
         "Resource": "arn:aws:s3:::oversee-screenshots-ACCOUNT_ID"
       },
       {
         "Sid": "UseInputQueue",
         "Effect": "Allow",
         "Action": ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"],
         "Resource": "INPUT_QUEUE_ARN"
       },
       {
         "Sid": "SendResults",
         "Effect": "Allow",
         "Action": "sqs:SendMessage",
         "Resource": "RESULTS_QUEUE_ARN"
       }
     ]
   }
   ```

6. Policy name: `oversee-classifier-access`. Click **Create policy**.

If the role already exists from before 2026-10-16, its policy lacks `s3:DeleteObject`. Open the
role, click `oversee-classifier-access`, click **Edit**, change the first statement to the one
above (Sid `ReadAndDeleteOriginals`), and click **Next**, then **Save changes**. Without it, the
classifier still works, but every delete fails with a warning in its log and screenshots stay
in the bucket until the lifecycle rule (§4) removes them.

**Check:** the role's **Permissions** tab lists `AWSLambdaBasicExecutionRole` and
`oversee-classifier-access`, and nothing else, and `oversee-classifier-access` allows
`s3:GetObject` and `s3:DeleteObject` on `assets/*`.

## 8. Delivery to Django (EventBridge Pipe)

A Pipe takes each result from the results queue and posts it to Django (design §4.1, spec
§6.1). **Do this section only once Django is deployed with its results endpoint (task A-23).**
Until then the pipeline works without it: results wait in the results queue, and you read them
in the Console in §12. This section replaced an IAM user for a Django fetcher on 2026-10-17; if
you created `oversee-django-results-reader`, delete it (§13 step 6).

Labels below are as AWS documented them in 2026-10; if a screen differs, send a screenshot.

The token. Make one long random value on your computer, in a terminal:

```
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Put it in the deployed Django's environment, in the setting its results endpoint names. Keep
the terminal open for step 3, then close it. **Do not screenshot it or paste it into a chat.**

The connection (holds the token):

1. Search **Amazon EventBridge**. Under **Integration**, open **API destinations**, then the
   **Connections** tab, and click **Create connection**.
2. Name: `oversee-django`. Destination type: **Other**.
3. Authorization type: **API Key**. API key name: `X-Oversee-Token`. Value: paste the token.
   Click **Create**. AWS keeps the value in Secrets Manager; you will not see it again.

The API destination (Django's results URL):

4. Back in **API destinations**, click **Create API destination**.
5. Name: `oversee-django-results`. API destination endpoint:
   `https://<your Django host>/api/v1/classifier/results`. It must start with `https://`.
   HTTP method: **POST**. Invocation rate limit per second: `10`.
6. Connection: **Use an existing connection**, `oversee-django`. Click **Create**.

The Pipe:

7. Under **Pipes**, click **Create pipe**. Name: `oversee-results-to-django`.
8. Source: **Amazon SQS**, queue `oversee-classifier-results`. Under **Additional settings**,
   batch size `1` and maximum batching window `0`.
9. Skip **Filtering** and **Enrichment**.
10. Target: **API destination**, `oversee-django-results`. Open **Target Input Transformer**
    and set the transformer to exactly:

    ```
    {"result": <$.body>}
    ```

    Without the `{"result": ...}` wrapper, the body loses its quotes and Django receives
    invalid JSON (spec §6.1).
11. Under **Pipe settings → Permissions**, choose **Create a new role for this specific
    resource**. Under logging, choose CloudWatch Logs at level **ERROR**, and leave **Include
    execution data** unticked, so the logs never hold result bodies or keys (spec NFR-A5).
12. Click **Create pipe**, and wait until its status is **Running**.

**Check:** screenshots of the connection (authorization **API Key**, header `X-Oversee-Token`,
never the value), the API destination (the `https://` URL, **POST**, rate limit 10), and the
Pipe's **Settings** showing the source queue, batch size 1, the target, and the transformer. In
**IAM → Roles**, the role the Pipe created allows only `sqs:ReceiveMessage`,
`sqs:DeleteMessage`, and `sqs:GetQueueAttributes` on `oversee-classifier-results` and
`events:InvokeApiDestination` on `oversee-django-results`. Then do the §12 first test: the
result now arrives in Django, and the results queue stays empty.

To change the token later, set the new value in Django and in the connection (**Edit**) at
about the same time. Results posted in between get `401` and stay in the queue; they go through
once both sides match.

## 9. Classifier Lambda and its trigger

The image must contain the results-queue code, so it must be built from commit `714ec2b` or
later. Image `build-4` is older and still has the code that called Django directly; with it,
every run fails with "missing environment variables". If your newest image is older, make a new
zip and build again
(§3) before this section.

1. In **Lambda**, click **Create function**.
2. Choose **Container image**. Function name: `oversee-classifier`.
3. Container image URI: click **Browse images**, pick the repository `oversee-classifier` and
   the newest image, and click **Select image**.
4. Architecture: **x86_64**. In the Console as of 2026-10, this is the default: leave the
   **ARM64 architecture** switch under **Additional settings** off.
5. Choose the role `oversee-classifier-lambda-role`. As of 2026-10, turn on the **Custom
   execution role** switch under **Additional settings** and pick **Use an existing role**; in
   older Consoles it is under **Change default execution role**. Leave every other switch off.
6. Click **Create function**.
7. **Configuration → General configuration → Edit:**
   - Memory: `3008` MB. This account allows no more (the Console says "Member must have value
     less than or equal to 3008"). If yours allows it, `4096` gives more CPU; task A-14 decides.
   - Ephemeral storage: `512` MB.
   - Timeout: `5` min `0` sec. The first runs on a new copy took over a minute to load the model
     (2026-10-13), and a 1-minute timeout made every run fail (design §3.4).
   - **Save.**
8. **Configuration → Environment variables → Edit**, add two. Type the key names by hand: a
   pasted name can carry an invisible space, and the Console then refuses it with "The key must
   start with a letter".
   - `RESULTS_QUEUE_URL`: the queue URL from §5 (it starts with `https://sqs.us-east-1.`).
   - `ORIGINALS_PREFIX`: `assets/`
   - **Save.**
9. In **Function overview**, click **Add trigger**:
   - Source: **SQS**. SQS queue: `oversee-classifier-queue`.
   - Tick **Activate trigger**.
   - Batch size: `1`. Batch window: `0`.
   - Maximum concurrency: `5`.
   - Under **Additional settings**, tick **Report batch item failures**.
   - Click **Add**.
10. Wait until the trigger's state is **Enabled** (refresh; it shows **Creating** or
    **Updating** first, and **Activate trigger: No** until then). Expand **Details** and check
    **Report batch item failures: Yes**. If it says No, select the trigger, click **Edit**, tick
    it, and save. Without it, Lambda deletes a message the handler asked to retry.

**Check:** screenshots of **General configuration**, **Environment variables** (nothing secret
is in them), and **Triggers** showing the queue as **Enabled** with batch size 1 and maximum
concurrency 5, **Activate trigger: Yes**, and **Report batch item failures: Yes**.

## 10. Bucket notification

This connects the bucket to the input queue. Do it after §9, so the first messages have
somewhere to go.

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
the input queue; the classifier skips it, so the results queue stays empty.

## 11. Stuck-message alarms (CloudWatch)

There is no dead-letter queue, so these alarms are how a lasting failure gets noticed (FR-A5).
The first watches the input queue (classification is failing); the second watches the results
queue (Django is not taking results).

**When (decided 2026-10-15).** Not during the first setup. Create the input-queue alarm (steps
1 to 8) at the start of task A-13, and the results-queue alarm (step 9) once the Pipe in §8
delivers to Django (task A-24). Until then, check for failures by hand: the Lambda's **Monitor** tab
(**Errors**), its logs in CloudWatch, and whether the input queue empties.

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
   alarms send nothing.
9. Repeat steps 1 to 7 for the results queue, with these differences: in step 2 pick
   `oversee-classifier-results`; in step 6 choose **Select an existing SNS topic** and
   `oversee-classifier-alerts`; in step 7 name it `oversee-classifier-stuck-results`.

Until the Pipe runs (task A-24), nothing takes results off the results queue, so the second
alarm fires one hour after a test result arrives. That is expected; §12 says how to clear
the queue after a test.

**Check:** both alarms are listed (their state may say **Insufficient data** at first, which is
fine) and the topic's subscription shows **Confirmed** under **SNS → Subscriptions**.

## 12. First test

A short smoke test. The full end-to-end checks are task A-13, with drawn test images.

1. Use an image with no personal or company information on it, for example a screenshot of an
   empty Notepad window saved as `.png`.
2. In **S3**, open the bucket, then the `assets/` folder, and click **Upload → Add files**,
   choose the image, and click **Upload**.
3. Wait up to ten minutes. The first runs on a new copy are slow, because Lambda reads the
   image and the model from storage the first time (design §3.4). On 2026-10-13 a later upload
   gave its result in about a minute.
4. Open **SQS → `oversee-classifier-results` → Send and receive messages**, and click **Poll
   for messages**. Open the message that appears and look at its **Body**. Once the Pipe in §8
   runs, the message goes to Django within seconds and polling shows nothing; check that
   Django saved the result instead.
5. When you have checked it, go back to the queue and click **Purge**, then confirm, so the
   test result does not set off the results alarm an hour later.

**Check:** the body looks like
`{"bucket": "oversee-screenshots-ACCOUNT_ID", "key": "assets/...png", "sha256": "...", "model": "...", "classified_at": "...", "status": "done", "scores": {...}}`,
and the image is no longer in the bucket's `assets/` folder (refresh it), because the classifier
deletes each image once its result is sent. If the image is still there, the role is missing
`s3:DeleteObject` (§7), and the log has a line with `delete=failed`.
If no message arrives within ten minutes, open **Lambda → `oversee-classifier` → Monitor → View
CloudWatch logs**, open the newest log stream, and send the newest lines.

Polling in the Console hides a message for the queue's visibility timeout (one minute), so if
you poll twice quickly the second poll may show nothing. That is normal.

## 13. Removing everything

In this order, so nothing is left waiting on something already deleted. The budget from §1 is
kept.

1. **S3** → bucket → **Properties** → **Event notifications**: delete `classify-originals`.
2. **Amazon EventBridge**: delete the Pipe `oversee-results-to-django`, then the API
   destination `oversee-django-results`, then the connection `oversee-django` (its secret goes
   with it). Tell whoever runs the Django server, because results stop arriving.
3. **Lambda**: delete `oversee-classifier` (its trigger goes with it).
4. **SQS**: delete `oversee-classifier-queue` and `oversee-classifier-results`.
5. **CloudWatch → Alarms**: delete `oversee-classifier-stuck-messages` and
   `oversee-classifier-stuck-results`. **SNS → Topics**: delete `oversee-classifier-alerts`.
6. **IAM → Users**: delete `oversee-django-results-reader`, if it exists from before 2026-10-17
   (its access key goes with it).
7. **IAM → Roles**: delete `oversee-classifier-lambda-role`,
   `codebuild-oversee-classifier-image-service-role`, and the role the Pipe created in §8.
8. **CodeBuild**: delete the project `oversee-classifier-image`.
9. **CloudWatch → Log groups**: delete `/aws/codebuild/oversee-classifier-image`,
   `/aws/lambda/oversee-classifier`, and the Pipe's log group if §8 created one.
10. **ECR**: delete the repository `oversee-classifier` (its images go with it).
11. **S3**: for each of the two buckets, `oversee-screenshots-ACCOUNT_ID` and
    `oversee-build-source-ACCOUNT_ID`, select it, click **Empty** and confirm, then **Delete**
    and confirm.

**Check:** searching each service for `oversee` finds nothing, apart from the budget.
