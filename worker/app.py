"""OCR worker.

Triggered by SQS. Each SQS message carries an S3 "object created" event.
The worker:
  1. downloads the image from S3,
  2. runs Tesseract OCR (English, or English + Hindi) and scores its confidence,
  3. analyses the text: document type, dates and deadlines, amounts, rooms,
  4. saves everything to DynamoDB,
  5. publishes a "document processed" event to an SNS topic. Subscribers
     (deadline indexer Lambda, each user's email alerts) react to it
     independently. The message carries the owner's userId and a "notify"
     flag, and each email subscription's filter policy picks out only its
     own user's messages.

Fault tolerance: if anything raises, the exception propagates, Lambda reports
failure, and SQS keeps the message. It becomes visible again after the queue's
visibility timeout and is retried. After MAX_RECEIVES failed attempts SQS moves
it to the dead letter queue.
"""

import json
import os
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone

import boto3

from analyze import IST, analyze
from ocr import run_ocr

TABLE_NAME = os.environ.get("TABLE_NAME", "documents")
PROFILES_TABLE = os.environ.get("PROFILES_TABLE", "")
TOPIC_ARN = os.environ.get("TOPIC_ARN", "")
SITE_URL = os.environ.get("SITE_URL", "")
MAX_RECEIVES = int(os.environ.get("MAX_RECEIVES", "3"))

s3 = boto3.client("s3")
sns = boto3.client("sns")
_ddb = boto3.resource("dynamodb")
table = _ddb.Table(TABLE_NAME)
profiles_table = _ddb.Table(PROFILES_TABLE) if PROFILES_TABLE else None


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def fail_mode_on():
    # Read on every invocation so it can be flipped without redeploying code.
    return os.environ.get("FAIL_MODE", "false").lower() == "true"


def doc_id_from_key(key):
    """Keys look like uploads/<docId>/<filename>."""
    parts = key.split("/")
    if len(parts) >= 3 and parts[0] == "uploads":
        return parts[1]
    return key


def update_item(doc_id, **fields):
    names = {f"#{k}": k for k in fields}
    values = {f":{k}": v for k, v in fields.items()}
    expression = "SET " + ", ".join(f"#{k} = :{k}" for k in fields)
    table.update_item(
        Key={"docId": doc_id},
        UpdateExpression=expression,
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )


def reference_date(uploaded_at):
    """Dates without a year are read relative to the day the document was uploaded."""
    try:
        when = datetime.fromisoformat(uploaded_at.replace("Z", "+00:00"))
        return when.astimezone(IST).date()
    except (AttributeError, ValueError):
        return datetime.now(IST).date()


def format_date(iso_date, time_str=""):
    when = datetime.strptime(iso_date, "%Y-%m-%d").strftime("%a %d %b %Y")
    if time_str:
        hour, minute = (int(x) for x in time_str.split(":"))
        suffix = "AM" if hour < 12 else "PM"
        when += f", {hour % 12 or 12}:{minute:02d} {suffix}"
    return when


def email_text(item):
    lines = [f"DocQueue read a new {item['docTypeLabel'].lower()}: {item['filename']}", ""]
    upcoming = [d for d in item["dates"] if d["kind"] in ("deadline", "event")
                and d["date"] >= datetime.now(IST).date().isoformat()]
    if upcoming:
        lines.append("Coming up:")
        for d in upcoming:
            tag = "DEADLINE" if d["kind"] == "deadline" else "Event"
            lines.append(f"  - [{tag}] {format_date(d['date'], d['time'])}: {d['title']}")
        lines.append("")
    if item["amounts"]:
        lines.append("Amounts: " + ", ".join(item["amounts"]))
    if item["rooms"]:
        lines.append("Rooms: " + ", ".join(item["rooms"]))
    if item["quality"] == "poor":
        lines.append("")
        lines.append(f"Note: OCR confidence was low ({item['confidence']}%). Check the text against the photo.")
    if SITE_URL:
        lines += ["", f"Open DocQueue: {SITE_URL}"]
    return "\n".join(lines)


def alerts_on(user_id):
    """Does this user want email alerts? (Set on the Profile page.)"""
    if not user_id or profiles_table is None:
        return False
    try:
        profile = profiles_table.get_item(Key={"userId": user_id}).get("Item") or {}
    except Exception as exc:  # noqa: BLE001 - a profile lookup must never fail the document
        print(json.dumps({"warning": "profile lookup failed", "error": str(exc)}))
        return False
    return bool(profile.get("alertsOn"))


def publish_event(item):
    """Fan-out: one SNS message, delivered to every subscriber that wants it."""
    if not TOPIC_ARN:
        return
    has_deadline = bool(item["deadlineCount"])
    notify = has_deadline and alerts_on(item.get("userId", ""))
    event = {
        "type": "DocumentProcessed",
        "docId": item["docId"],
        "userId": item.get("userId", ""),
        "filename": item["filename"],
        "docType": item["docType"],
        "docTypeLabel": item["docTypeLabel"],
        "confidence": item["confidence"],
        "dates": item["dates"],
        "processedAt": item["processedAt"],
    }
    subject = f"[DocQueue] {item['docTypeLabel']}: {item['filename']}"[:100]
    sns.publish(
        TopicArn=TOPIC_ARN,
        Subject=subject,
        MessageStructure="json",
        Message=json.dumps({
            "default": json.dumps(event),      # Lambda subscribers get the JSON event
            "email": email_text(item),          # email subscribers get readable text
        }),
        MessageAttributes={
            "eventType": {"DataType": "String", "StringValue": "DocumentProcessed"},
            "userId": {"DataType": "String", "StringValue": item.get("userId") or "none"},
            "notify": {"DataType": "String", "StringValue": "true" if notify else "false"},
            "docType": {"DataType": "String", "StringValue": item["docType"]},
            "hasDeadline": {"DataType": "String", "StringValue": "true" if has_deadline else "false"},
            "quality": {"DataType": "String", "StringValue": item["quality"]},
        },
    )


def process_s3_record(rec, receive_count):
    bucket = rec["s3"]["bucket"]["name"]
    key = urllib.parse.unquote_plus(rec["s3"]["object"]["key"])
    doc_id = doc_id_from_key(key)
    uploaded_at = rec.get("eventTime", now_iso())

    existing = table.get_item(Key={"docId": doc_id}).get("Item", {})
    lang = existing.get("lang", "eng")
    filename = existing.get("filename") or os.path.basename(key)
    owner = existing.get("userId", "")

    update_item(
        doc_id,
        status="PROCESSING",
        attempts=receive_count,
        uploadedAt=uploaded_at,
        startedAt=now_iso(),
        s3Key=key,
    )

    try:
        if fail_mode_on():
            raise RuntimeError("Simulated worker failure (FAIL_MODE is on)")

        local_path = os.path.join(tempfile.gettempdir(), os.path.basename(key))  # /tmp on Lambda
        s3.download_file(bucket, key, local_path)

        started = time.perf_counter()
        result = run_ocr(local_path, lang)
        ocr_ms = int((time.perf_counter() - started) * 1000)
        try:
            os.remove(local_path)
        except OSError:
            pass

        text = result["text"]
        info = analyze(text, reference_date(uploaded_at))

        item = {
            "docId": doc_id,
            "userId": owner,
            "filename": filename,
            "status": "DONE",
            "text": text,
            "textLower": text.lower(),
            "wordCount": len(text.split()),
            "ocrMs": ocr_ms,
            "confidence": result["confidence"],
            "quality": result["quality"],
            "lowConfidenceWords": result["lowConfidenceWords"],
            "processedAt": now_iso(),
            "lastError": "",
            **info,
        }
        update_item(doc_id, **{k: v for k, v in item.items() if k not in ("docId", "filename", "userId")})
        publish_event(item)

        print(json.dumps({"docId": doc_id, "status": "DONE", "ocrMs": ocr_ms,
                          "confidence": result["confidence"], "docType": info["docType"],
                          "deadlines": info["deadlineCount"], "attempt": receive_count}))

    except Exception as exc:  # noqa: BLE001 - record any failure, then re-raise
        final = receive_count >= MAX_RECEIVES
        update_item(
            doc_id,
            status="FAILED" if final else "RETRYING",
            lastError=str(exc)[:500],
            failedAt=now_iso(),
        )
        print(json.dumps({"docId": doc_id, "status": "FAILED" if final else "RETRYING",
                          "attempt": receive_count, "error": str(exc)}))
        raise


def lambda_handler(event, context):
    for record in event.get("Records", []):
        receive_count = int(record.get("attributes", {}).get("ApproximateReceiveCount", "1"))
        body = json.loads(record["body"])

        # S3 sends a one-off s3:TestEvent when notifications are configured.
        if body.get("Event") == "s3:TestEvent":
            print("Ignoring S3 test event")
            continue

        for rec in body.get("Records", []):
            process_s3_record(rec, receive_count)

    return {"ok": True}
