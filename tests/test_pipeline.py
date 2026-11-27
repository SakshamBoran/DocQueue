"""Local tests against mocked AWS (moto). No AWS account or Tesseract needed.

Run from the project root:
    pip install -r tests/requirements.txt
    python -m pytest tests -v
"""

import importlib
import json
import os
import sys
import types
from datetime import date, datetime, timedelta, timezone

import boto3
import pytest
from moto import mock_aws

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGION = "ap-south-1"
BUCKET = "test-docs"
TABLE = "test-documents"
DEADLINES = "test-deadlines"
PROFILES = "test-profiles"
ALICE = {"sub": "alice-0001", "email": "alice@example.com", "name": "Alice"}
BOB = {"sub": "bob-0002", "email": "bob@example.com", "name": "Bob"}
IST = timezone(timedelta(hours=5, minutes=30))

FAKE_TEXT_LINES = [
    "HOSTEL NOTICE",
    "Fee payment last date is {due}.",
    "Mess timings change to 7 PM in room L401.",
]


@pytest.fixture(autouse=True)
def aws_env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("TABLE_NAME", TABLE)
    monkeypatch.setenv("DEADLINES_TABLE", DEADLINES)
    monkeypatch.setenv("PROFILES_TABLE", PROFILES)
    monkeypatch.setenv("BUCKET_NAME", BUCKET)
    monkeypatch.setenv("MAX_RECEIVES", "3")
    monkeypatch.setenv("FAIL_MODE", "false")


@pytest.fixture
def aws(monkeypatch):
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET,
                         CreateBucketConfiguration={"LocationConstraint": REGION})
        ddb = boto3.resource("dynamodb", region_name=REGION)
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[{"AttributeName": "docId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "docId", "AttributeType": "S"},
                                  {"AttributeName": "userId", "AttributeType": "S"},
                                  {"AttributeName": "createdAt", "AttributeType": "S"}],
            GlobalSecondaryIndexes=[{
                "IndexName": "UserDocs",
                "KeySchema": [{"AttributeName": "userId", "KeyType": "HASH"},
                              {"AttributeName": "createdAt", "KeyType": "RANGE"}],
                "Projection": {"ProjectionType": "ALL"},
            }],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.create_table(
            TableName=PROFILES,
            KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.create_table(
            TableName=DEADLINES,
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"},
                       {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                  {"AttributeName": "sk", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        # SNS topic with an SQS "probe" subscriber so tests can read what was published.
        sns = boto3.client("sns", region_name=REGION)
        sqs = boto3.client("sqs", region_name=REGION)
        topic_arn = sns.create_topic(Name="test-events")["TopicArn"]
        probe_url = sqs.create_queue(QueueName="probe")["QueueUrl"]
        probe_arn = sqs.get_queue_attributes(QueueUrl=probe_url,
                                             AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        sns.subscribe(TopicArn=topic_arn, Protocol="sqs", Endpoint=probe_arn)
        monkeypatch.setenv("TOPIC_ARN", topic_arn)
        yield {"s3": s3, "table": ddb.Table(TABLE), "deadlines": ddb.Table(DEADLINES),
               "profiles": ddb.Table(PROFILES), "sqs": sqs, "sns": sns, "topic": topic_arn,
               "probe": probe_url}


def load(module_dir):
    """Import app.py (and its sibling modules) from a folder, fresh, inside the mock."""
    path = os.path.join(ROOT, module_dir)
    for name in ("app", "ocr", "analyze"):
        sys.modules.pop(name, None)
    sys.path.insert(0, path)
    try:
        return importlib.import_module("app")
    finally:
        sys.path.remove(path)


def load_analyze():
    sys.modules.pop("analyze", None)
    sys.path.insert(0, os.path.join(ROOT, "worker"))
    try:
        return importlib.import_module("analyze")
    finally:
        sys.path.pop(0)


def future_date(days):
    return datetime.now(IST).date() + timedelta(days=days)


@pytest.fixture
def fake_tesseract(monkeypatch):
    due = future_date(10).strftime("%d %B %Y")
    lines = [line.format(due=due) for line in FAKE_TEXT_LINES]

    def image_to_data(img, lang="eng", config="", output_type=None):
        data = {k: [] for k in ("text", "conf", "block_num", "par_num", "line_num")}
        for n, line in enumerate(lines, start=1):
            for word in line.split():
                data["text"].append(word)
                data["conf"].append(91.5)
                data["block_num"].append(1)
                data["par_num"].append(1)
                data["line_num"].append(n)
        data["text"].append("")          # Tesseract also returns empty layout rows
        data["conf"].append(-1)
        for k in ("block_num", "par_num", "line_num"):
            data[k].append(0)
        return data

    fake = types.ModuleType("pytesseract")
    fake.image_to_data = image_to_data
    fake.Output = types.SimpleNamespace(DICT="dict")
    monkeypatch.setitem(sys.modules, "pytesseract", fake)
    return {"due": future_date(10).isoformat()}


def png_bytes():
    from io import BytesIO
    from PIL import Image
    buf = BytesIO()
    Image.new("RGB", (200, 80), "white").save(buf, format="PNG")
    return buf.getvalue()


def sqs_event(key, receive_count=1):
    s3_event = {"Records": [{
        "eventTime": datetime.now(timezone.utc).isoformat(),
        "s3": {"bucket": {"name": BUCKET}, "object": {"key": key}},
    }]}
    return {"Records": [{
        "body": json.dumps(s3_event),
        "attributes": {"ApproximateReceiveCount": str(receive_count)},
    }]}


def as_user(event=None, user=ALICE):
    """Add what API Gateway's JWT authorizer adds: the verified token claims."""
    event = dict(event or {})
    event["requestContext"] = {"authorizer": {"jwt": {"claims": dict(user)}}}
    return event


def upload(aws, api, language="eng", user=ALICE):
    res = api.create_upload_url(as_user({"body": json.dumps({"filename": "notice.png",
                                                             "contentType": "image/png",
                                                             "language": language})}, user), None)
    body = json.loads(res["body"])
    aws["s3"].put_object(Bucket=BUCKET, Key=body["key"], Body=png_bytes())
    return body


def published_events(aws):
    msgs = aws["sqs"].receive_message(QueueUrl=aws["probe"], MaxNumberOfMessages=10,
                                      MessageAttributeNames=["All"]).get("Messages", [])
    return [json.loads(m["Body"]) for m in msgs]


# ---------------------------------------------------------------- analysis

def test_analyze_english_notice():
    a = load_analyze()
    text = ("EXAM CIRCULAR\nEnd semester examinations begin on 1st December 2026 at 9:30 AM in LT-1.\n"
            "Last date to submit the exam form is 29/11/2026.")
    r = a.analyze(text, date(2026, 11, 26))
    assert r["docType"] == "exam"
    assert r["language"] == "en"
    assert [(d["date"], d["kind"]) for d in r["dates"]] == [("2026-11-29", "deadline"),
                                                             ("2026-12-01", "event")]
    assert r["dates"][1]["time"] == "09:30"
    assert r["rooms"] == ["LT-1"]
    assert r["nextDate"] == "2026-11-29" and r["deadlineCount"] == 2


def test_analyze_hindi_notice_with_devanagari_digits():
    a = load_analyze()
    text = ("छात्रावास सूचना\nपरीक्षा ५ दिसंबर २०२६ से शुरू होगी।\n"
            "फीस जमा करने की अंतिम तिथि 30 नवंबर है।\nशुल्क: रु 2,500")
    r = a.analyze(text, date(2026, 11, 26))
    assert r["language"] == "hi"
    assert r["docType"] == "notice"
    assert [(d["date"], d["kind"]) for d in r["dates"]] == [("2026-11-30", "deadline"),
                                                             ("2026-12-05", "event")]
    assert r["amounts"] == ["₹2,500"]


def test_analyze_receipt_and_year_rollover():
    a = load_analyze()
    receipt = a.analyze("FEE RECEIPT\nDated 15.11.2026\nAmount paid: Rs 45,000\nTotal ₹45,000.00",
                        date(2026, 11, 26))
    assert receipt["docType"] == "receipt"
    assert receipt["amounts"] == ["₹45,000"]
    assert receipt["deadlineCount"] == 0          # a receipt date is not a deadline

    notice = a.analyze("NOTICE\nThe library will reopen on 5 January.", date(2026, 12, 20))
    assert notice["dates"][0]["date"] == "2027-01-05"


# ---------------------------------------------------------------- API

def test_upload_url_rejects_unsupported_type_and_language(aws):
    api = load("api")
    bad_type = api.create_upload_url(as_user({"body": json.dumps({"filename": "a.pdf",
                                                                  "contentType": "application/pdf"})}), None)
    bad_lang = api.create_upload_url(as_user({"body": json.dumps({"filename": "a.png", "contentType": "image/png",
                                                                  "language": "fra"})}), None)
    assert bad_type["statusCode"] == 400 and bad_lang["statusCode"] == 400


def test_upload_url_creates_record_and_presigned_url(aws):
    api = load("api")
    res = api.create_upload_url(as_user({"body": json.dumps({"filename": "my notice!.png",
                                                             "contentType": "image/png",
                                                             "language": "eng+hin"})}), None)
    assert res["statusCode"] == 200
    body = json.loads(res["body"])
    assert body["key"] == f"uploads/{body['docId']}/my_notice_.png"
    assert "X-Amz-Signature" in body["uploadUrl"]

    item = aws["table"].get_item(Key={"docId": body["docId"]})["Item"]
    assert item["status"] == "UPLOADING" and item["lang"] == "eng+hin"
    assert item["userId"] == ALICE["sub"]


def test_get_document_validates_id(aws):
    api = load("api")
    res = api.get_document(as_user({"pathParameters": {"docId": "../etc"}}), None)
    assert res["statusCode"] == 400


# ---------------------------------------------------------------- full flow

def test_full_flow_ocr_analysis_fanout_and_deadlines(aws, fake_tesseract):
    api = load("api")
    up = upload(aws, api, language="eng+hin")

    worker = load("worker")
    worker.lambda_handler(sqs_event(up["key"]), None)

    item = aws["table"].get_item(Key={"docId": up["docId"]})["Item"]
    assert item["status"] == "DONE"
    assert item["text"].splitlines()[0] == "HOSTEL NOTICE"
    assert item["confidence"] == 92 and item["quality"] == "good"
    assert item["docType"] == "notice"
    assert item["rooms"] == ["L401"]
    assert item["nextDate"] == fake_tesseract["due"]

    # The worker published one event to SNS, with attributes for filter policies.
    events = published_events(aws)
    assert len(events) == 1
    envelope = events[0]
    attrs = envelope["MessageAttributes"]
    assert attrs["hasDeadline"]["Value"] == "true"
    assert attrs["userId"]["Value"] == ALICE["sub"]
    assert attrs["eventType"]["Value"] == "DocumentProcessed"
    assert attrs["notify"]["Value"] == "false"      # Alice hasn't turned alerts on
    event = json.loads(envelope["Message"])
    assert event["type"] == "DocumentProcessed" and event["docId"] == up["docId"]

    # Subscriber: the indexer receives the same SNS envelope and fills the Deadlines table.
    indexer = load("indexer")
    assert indexer.lambda_handler({"Records": [{"Sns": envelope}]}, None) == {"indexed": 1}
    # Reprocessing the same document replaces its entries instead of duplicating them.
    indexer.lambda_handler({"Records": [{"Sns": envelope}]}, None)

    api = load("api")
    deadlines = json.loads(api.list_deadlines(as_user(), None)["body"])
    assert deadlines["count"] == 1
    assert deadlines["deadlines"][0]["kind"] == "deadline"
    assert deadlines["deadlines"][0]["date"] == fake_tesseract["due"]

    hits = json.loads(api.list_documents(as_user({"queryStringParameters": {"q": "MESS"}}), None)["body"])
    assert hits["count"] == 1 and hits["documents"][0]["docTypeLabel"] == "Notice"
    full = json.loads(api.get_document(as_user({"pathParameters": {"docId": up["docId"]}}), None)["body"])
    assert full["dates"][0]["kind"] == "deadline"

    # Removing an event from Coming up deletes only that Deadlines item.
    deadline_id = deadlines["deadlines"][0]["id"]
    assert "#" not in deadline_id
    bad = api.delete_deadline(as_user({"pathParameters": {"deadlineId": "../x"}}), None)
    assert bad["statusCode"] == 400
    ok = api.delete_deadline(as_user({"pathParameters": {"deadlineId": deadline_id}}), None)
    assert ok["statusCode"] == 200
    assert json.loads(api.list_deadlines(as_user(), None)["body"])["count"] == 0
    again = api.delete_deadline(as_user({"pathParameters": {"deadlineId": deadline_id}}), None)
    assert again["statusCode"] == 404
    still = aws["table"].get_item(Key={"docId": up["docId"]})["Item"]
    assert still["status"] == "DONE"          # the document itself is untouched


def test_worker_ignores_s3_test_event(aws, fake_tesseract):
    worker = load("worker")
    event = {"Records": [{"body": json.dumps({"Event": "s3:TestEvent"}),
                          "attributes": {"ApproximateReceiveCount": "1"}}]}
    assert worker.lambda_handler(event, None) == {"ok": True}


def test_fail_mode_retries_then_marks_failed(aws, fake_tesseract, monkeypatch):
    api = load("api")
    up = upload(aws, api)
    worker = load("worker")
    monkeypatch.setenv("FAIL_MODE", "true")

    # Attempts 1 and 2: the exception must escape so SQS keeps the message.
    for attempt in (1, 2):
        with pytest.raises(RuntimeError):
            worker.lambda_handler(sqs_event(up["key"], attempt), None)
        item = aws["table"].get_item(Key={"docId": up["docId"]})["Item"]
        assert item["status"] == "RETRYING"
        assert item["attempts"] == attempt

    # Attempt 3 is the last one before SQS moves it to the dead letter queue.
    with pytest.raises(RuntimeError):
        worker.lambda_handler(sqs_event(up["key"], 3), None)
    assert aws["table"].get_item(Key={"docId": up["docId"]})["Item"]["status"] == "FAILED"
    assert published_events(aws) == []        # nothing is announced for a failed job

    # After the bug is fixed, a redriven message succeeds.
    monkeypatch.setenv("FAIL_MODE", "false")
    worker.lambda_handler(sqs_event(up["key"], 1), None)
    assert aws["table"].get_item(Key={"docId": up["docId"]})["Item"]["status"] == "DONE"


# ---------------------------------------------------------------- sign-in and profiles

def test_every_route_needs_a_signed_in_user(aws):
    api = load("api")
    for handler in (api.create_upload_url, api.list_documents, api.get_document,
                    api.list_deadlines, api.delete_deadline, api.get_profile, api.update_profile):
        assert handler({}, None)["statusCode"] == 401


def test_users_only_see_their_own_documents_and_deadlines(aws, fake_tesseract):
    api = load("api")
    up = upload(aws, api, user=ALICE)
    worker = load("worker")
    worker.lambda_handler(sqs_event(up["key"]), None)
    indexer = load("indexer")
    indexer.lambda_handler({"Records": [{"Sns": published_events(aws)[0]}]}, None)

    api = load("api")
    mine = json.loads(api.list_documents(as_user({}, ALICE), None)["body"])
    theirs = json.loads(api.list_documents(as_user({}, BOB), None)["body"])
    assert mine["count"] == 1 and theirs["count"] == 0
    peek = api.get_document(as_user({"pathParameters": {"docId": up["docId"]}}, BOB), None)
    assert peek["statusCode"] == 404
    assert json.loads(api.list_deadlines(as_user({}, BOB), None)["body"])["count"] == 0
    dl = json.loads(api.list_deadlines(as_user({}, ALICE), None)["body"])["deadlines"][0]
    stolen = api.delete_deadline(as_user({"pathParameters": {"deadlineId": dl["id"]}}, BOB), None)
    assert stolen["statusCode"] == 404
    assert json.loads(api.list_deadlines(as_user({}, ALICE), None)["body"])["count"] == 1


def test_profile_defaults_validation_and_alert_subscription(aws):
    api = load("api")
    first = json.loads(api.get_profile(as_user({}, ALICE), None)["body"])
    assert first["name"] == "Alice" and first["email"] == ALICE["email"]
    assert first["alertsOn"] is False and first["alertStatus"] == "off"

    bad = api.update_profile(as_user({"body": json.dumps({"year": "9"})}), None)
    assert bad["statusCode"] == 400
    bad = api.update_profile(as_user({"body": json.dumps({"reminderDays": 5})}), None)
    assert bad["statusCode"] == 400

    res = api.update_profile(as_user({"body": json.dumps({
        "name": "Alice B", "branch": "COE", "year": "3", "alertsOn": True, "reminderDays": 1})}), None)
    assert res["statusCode"] == 200
    body = json.loads(res["body"])
    assert body["branch"] == "COE" and body["year"] == "3" and body["reminderDays"] == 1
    assert body["alertStatus"] in ("pending", "confirmed")

    subs = aws["sns"].list_subscriptions_by_topic(TopicArn=aws["topic"])["Subscriptions"]
    email_subs = [x for x in subs if x["Protocol"] == "email"]
    assert len(email_subs) == 1 and email_subs[0]["Endpoint"] == ALICE["email"]
    policy = aws["sns"].get_subscription_attributes(
        SubscriptionArn=email_subs[0]["SubscriptionArn"])["Attributes"]["FilterPolicy"]
    assert json.loads(policy) == {"userId": [ALICE["sub"]], "notify": ["true"]}


def test_alerts_on_sets_notify_and_reminder_targets_one_user(aws, fake_tesseract, monkeypatch):
    api = load("api")
    api.update_profile(as_user({"body": json.dumps({"alertsOn": True, "reminderDays": 2})}), None)
    up = upload(aws, api)
    worker = load("worker")
    worker.lambda_handler(sqs_event(up["key"]), None)
    envelope = published_events(aws)[0]
    assert envelope["MessageAttributes"]["notify"]["Value"] == "true"

    # Put one of Alice's deadlines exactly 2 days out, and one of Bob's.
    day = future_date(2).isoformat()
    for user in (ALICE, BOB):
        aws["deadlines"].put_item(Item={"pk": f"USER#{user['sub']}", "sk": f"{day}#{'a' * 32}#0",
                                        "date": day, "time": "", "kind": "deadline",
                                        "title": "Submit the form", "docId": "a" * 32,
                                        "filename": "form.png"})
    sys.modules.pop("app", None)
    sys.path.insert(0, os.path.join(ROOT, "reminder"))
    try:
        reminder = importlib.import_module("app")
    finally:
        sys.path.pop(0)
    assert reminder.lambda_handler({}, None) == {"remindersSent": 1}   # Bob has no profile
    sent = [e for e in published_events(aws) if e["MessageAttributes"]["eventType"]["Value"] == "Reminder"]
    assert len(sent) == 1 and sent[0]["MessageAttributes"]["userId"]["Value"] == ALICE["sub"]
