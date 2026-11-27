# DocQueue

**Asynchronous messaging in the cloud: an event-driven, serverless pipeline that reads college notices and reminds you of their deadlines.**

UCS531 Cloud Computing project, Thapar Institute of Engineering and Technology, Patiala
Saksham Boran (1024030856) · Anand Deep Singh (1024030863) · Diya Bishnoi (1024030858)
Faculty advisor: Anil Singh · Lab L401, Friday

**Live:** https://drxlizarag6jc.cloudfront.net (create an account with your name, email and password)

---

## What it does

Photograph a notice, circular or receipt and upload it. DocQueue:

- reads the text with OCR in **English or English + Hindi**, with a **confidence score** that flags blurry photos;
- works out the **document type** (exam, schedule, event, fee, receipt, holiday, hostel, library…);
- extracts **dates and deadlines, times, rooms and amounts** (Hindi months and Devanagari digits included);
- lists your upcoming deadlines and events on a **Coming up** page, coloured darker as they get closer, with one-click **Google Calendar / Outlook / .ics**;
- **emails you** when a notice with a deadline is read, and sends a **daily reminder** N days before each deadline;
- keeps every user's documents, deadlines and alerts **private** to their own account.

Under the hood, the upload never waits for the slow OCR step, a crashed worker never loses a document, and one "document processed" event fans out to independent subscribers.

## Architecture

![DocQueue architecture](docs/architecture.png)

1. The user signs in with **Amazon Cognito** on the HTTPS site served by **CloudFront** (from an S3 website bucket).
2. **API Gateway** checks the Cognito token (JWT authorizer) and calls a Lambda that records the document and returns a 5-minute **pre-signed S3 URL**.
3. The browser uploads the image straight to the private **S3** bucket, which sends an event to the **SQS** queue.
4. SQS triggers the **OCR worker** (a Lambda container image with Tesseract). It saves the text and findings to **DynamoDB** and publishes an event to **SNS**. A job that fails 3 times moves to the **dead letter queue**.
5. SNS fans out: the **deadline indexer** Lambda writes the user's Deadlines table, and the user's own **email subscription** (filtered by user id) sends an alert.
6. Every day at 08:00 IST, **EventBridge** runs the **reminder** Lambda, which sends reminders through the same topic.
7. **CloudWatch** keeps logs and a pipeline dashboard. Everything is defined in one **AWS SAM** template.

## Cloud concepts used

| Concept | AWS service | Where |
|---|---|---|
| Asynchronous messaging | SQS + dead letter queue | Upload events queue OCR jobs; 360 s visibility timeout, 3 receives, then DLQ |
| Publish/subscribe, message filtering | SNS | One event to the indexer and per-user email subscriptions (filter: `userId` + `notify = true`) |
| Serverless computing | Lambda | 10 functions, billed per invocation |
| Containers | Docker + ECR | OCR worker image (Python 3.12 + Tesseract eng/hin) |
| Elasticity | Lambda + SQS | Up to 5 workers in parallel, scales to zero |
| Object storage | S3 | Private encrypted uploads with a 30-day lifecycle; static website |
| NoSQL | DynamoDB | Documents (with `UserDocs` GSI), Deadlines (`pk = USER#id`, `sk = date#doc#n`), Profiles |
| Identity and access | Cognito, IAM | Email/password accounts; least-privilege role per function |
| API management | API Gateway | HTTP API, CORS, JWT authorizer on all 7 routes |
| CDN and HTTPS | CloudFront | Website over HTTPS from edge locations |
| Scheduled compute | EventBridge | `cron(30 2 * * ? *)` daily reminders |
| Monitoring | CloudWatch | Dashboard `docqueue-pipeline`, Lambda logs |
| Infrastructure as Code | SAM / CloudFormation | `template.yaml` builds the whole stack |

## Repository layout

| Path | What it is |
|---|---|
| `template.yaml` | All infrastructure as code (SAM / CloudFormation) |
| `samconfig.toml` | Deploy settings: stack `docqueue`, region `ap-southeast-2` |
| `api/app.py` | REST API Lambdas: upload URL, list/get documents, list/delete deadlines, get/update profile |
| `worker/app.py` | OCR worker: download → OCR → analyse → save → publish to SNS; retries and `FAIL_MODE` |
| `worker/ocr.py` | Image clean-up and Tesseract OCR with the confidence score |
| `worker/analyze.py` | Document type, dates and deadlines (English + Hindi), times, rooms, amounts |
| `worker/Dockerfile` | Python 3.12 slim + Tesseract with English and Hindi data |
| `indexer/app.py` | SNS subscriber that writes deadlines into the user's partition |
| `reminder/app.py` | Daily reminder Lambda (EventBridge schedule) |
| `frontend/` | Website: sign-in, upload, Coming up, Documents, Profile, How it works; light/dark theme |
| `frontend/auth.js` | Sign-up, verification, sign-in, token refresh and sign-out against Cognito |
| `frontend/config.js` | API URL and Cognito client id; written by `scripts/publish_frontend.py` on deploy |
| `scripts/local_server.py` | The whole pipeline on your laptop without AWS (add `--fake-auth` to practise sign-in) |
| `scripts/publish_frontend.py` | Writes `config.js` and uploads the site to S3, then refreshes CloudFront |
| `scripts/make_test_notices.py`, `make_samples.py` | Generate realistic test notices (dates relative to today) |
| `scripts/fail_mode.py`, `redrive.py` | Fault-tolerance demo: make the worker fail, then replay the DLQ |
| `scripts/burst_test.py` | Upload many documents at once and measure latency and throughput |
| `tests/test_pipeline.py` | 13 pytest tests against `moto` (a local fake of AWS) |
| `windows/` | One-click Windows scripts: setup, run locally, check, deploy, publish |
| `test_notices/`, `sample_docs/` | Ready-made notice images, including Hindi and a blurry photo |
| `docs/architecture.png` | The architecture diagram above |

## Run it locally (no AWS)

Needs Python 3.10+ and Tesseract (with the Hindi pack for Hindi).

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install pillow pytesseract
python scripts/local_server.py     # open http://localhost:8000
```

Add `--fake-auth` to try the sign-in screens (verification codes print in the terminal), or `--fail` to watch retries and the dead letter queue. On Windows, `windows\1_setup.bat` installs everything and `windows\2_run_local.bat` starts the server.

Run the tests:

```bash
pip install -r tests/requirements.txt
python -m pytest -q tests
```

## Deploy to AWS

Needs the AWS CLI v2, AWS SAM CLI, Docker and Python 3.12.

```bash
aws login --region ap-southeast-2          # or aws configure
sam build
sam deploy
python scripts/publish_frontend.py         # writes config.js, uploads the site, refreshes CloudFront
```

`sam deploy` prints the `WebsiteUrl` (CloudFront, HTTPS) and `ApiUrl`. On Windows, `windows\4_deploy.bat` runs all of this and logs to `deploy_log.txt`; `windows\5_publish.bat` republishes only the website.

To remove everything: empty the `docqueue-docs-<account>` and `docqueue-site-<account>` buckets, then `sam delete --stack-name docqueue --region ap-southeast-2`.

## Demo checklist

1. Create an account, enter the emailed code, set branch, year and alerts on the Profile page, and confirm the AWS subscription email.
2. Run `python scripts/make_test_notices.py`, then upload the placement drive notice and a Hindi notice (choose English + हिन्दी).
3. Watch Uploading → Processing → Done; open a notice to show its text, confidence, type and dates.
4. Show **Coming up** (darker = sooner), open an event, add it to Google Calendar, remove one.
5. Show the alert email, then in the AWS Console: the SQS queue, the DynamoDB tables, SNS subscriptions with their filter policies, and the CloudWatch dashboard.
6. Fault tolerance: `python scripts/fail_mode.py on`, upload, watch Retrying → Failed and the message land in the DLQ; then `fail_mode.py off` and `redrive.py start`.

## Key settings and why

| Setting | Value | Reason |
|---|---|---|
| Worker timeout / memory | 60 s / 1024 MB | OCR is CPU-heavy; Lambda gives CPU in proportion to memory |
| Queue visibility timeout | 360 s | At least 6× the worker timeout (AWS guidance) |
| `maxReceiveCount` | 3 | Retry glitches without looping forever on a bad file |
| SQS batch size / max concurrency | 1 / 5 | One bad image never fails others; bounded cost |
| Upload URL expiry | 300 s | Long enough to upload, short enough to be safe |
| Tokens | ID/access 60 min, refresh 30 days | Short-lived credentials, silent refresh |
| Email filter policy | `{"userId": [id], "notify": ["true"]}` | Each user only gets their own alerts, only for notices with deadlines |

## Limitations

Rule-based extraction can miss unusual wording; Tesseract struggles with handwriting, heavy blur and complex layouts. Cognito's built-in email sender allows about 50 emails a day (Amazon SES would lift this). Search is a filtered query over each user's documents, fine at student scale.

## License

MIT, see `LICENSE`.
