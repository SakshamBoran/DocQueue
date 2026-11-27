"""REST API handlers (behind Amazon API Gateway HTTP API).

Every route needs a signed-in user: API Gateway checks the Cognito ID token
(JWT authorizer) before the Lambda runs, and passes the token's claims in
event.requestContext.authorizer.jwt.claims. Each user only ever sees their own
documents, deadlines and profile.

POST   /upload-url          -> create a document record and a pre-signed S3 upload URL
GET    /documents?q=<word>  -> the user's documents, optionally filtered by a search term
GET    /documents/{docId}   -> one document with its full extracted text and analysis
GET    /deadlines           -> the user's upcoming deadlines and events
DELETE /deadlines/{id}      -> remove one deadline or event from the upcoming list
GET    /profile             -> the user's profile and alert settings
PUT    /profile             -> update the profile; turning alerts on subscribes the
                               user's email to the SNS topic with a filter policy
"""

import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config

TABLE_NAME = os.environ.get("TABLE_NAME", "documents")
DEADLINES_TABLE = os.environ.get("DEADLINES_TABLE", "deadlines")
PROFILES_TABLE = os.environ.get("PROFILES_TABLE", "profiles")
BUCKET_NAME = os.environ.get("BUCKET_NAME", "")
TOPIC_ARN = os.environ.get("TOPIC_ARN", "")
USER_DOCS_INDEX = "UserDocs"
URL_EXPIRY_SECONDS = 300
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
ALLOWED_TYPES = {"image/png": "png", "image/jpeg": "jpg"}
ALLOWED_LANGS = {"eng", "eng+hin"}
REMINDER_DAYS = {0, 1, 2, 3, 7}
PREVIEW_CHARS = 160
IST = timezone(timedelta(hours=5, minutes=30))

_region = os.environ.get("AWS_REGION", "ap-southeast-2")
s3 = boto3.client(
    "s3",
    region_name=_region,
    endpoint_url=f"https://s3.{_region}.amazonaws.com",
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
)
sns = boto3.client("sns", region_name=_region)
_ddb = boto3.resource("dynamodb", region_name=_region)
table = _ddb.Table(TABLE_NAME)
deadlines_table = _ddb.Table(DEADLINES_TABLE)
profiles_table = _ddb.Table(PROFILES_TABLE)


def _json_default(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"Not serialisable: {type(value)}")


def response(status, body):
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, default=_json_default),
    }


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def today_ist():
    return datetime.now(IST).date().isoformat()


def safe_filename(name):
    name = os.path.basename(name or "document")
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    return (name or "document")[:80]


# ------------------------------------------------------------ who is calling

def claims(event):
    """The verified Cognito ID token claims, added by the API Gateway JWT authorizer."""
    try:
        return event["requestContext"]["authorizer"]["jwt"]["claims"] or {}
    except (KeyError, TypeError):
        return {}


def user_id(event):
    return claims(event).get("sub", "")


def unauthorised():
    return response(401, {"error": "Please sign in again."})


def deadline_partition(uid):
    return f"USER#{uid}"


# ------------------------------------------------------------ documents

def create_upload_url(event, context):
    uid = user_id(event)
    if not uid:
        return unauthorised()
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return response(400, {"error": "Request body must be JSON."})

    content_type = (body.get("contentType") or "").lower()
    if content_type not in ALLOWED_TYPES:
        return response(400, {"error": "Only PNG and JPEG images are supported."})

    size = body.get("size")
    if isinstance(size, int) and size > MAX_UPLOAD_BYTES:
        return response(400, {"error": "Image is larger than 10 MB."})

    lang = body.get("language", "eng")
    if lang not in ALLOWED_LANGS:
        return response(400, {"error": "Language must be 'eng' or 'eng+hin'."})

    doc_id = uuid.uuid4().hex
    filename = safe_filename(body.get("filename"))
    key = f"uploads/{doc_id}/{filename}"

    table.put_item(Item={
        "docId": doc_id,
        "userId": uid,
        "filename": filename,
        "filenameLower": filename.lower(),
        "status": "UPLOADING",
        "createdAt": now_iso(),
        "attempts": 0,
        "lang": lang,
    })

    upload_url = s3.generate_presigned_url(
        "put_object",
        Params={"Bucket": BUCKET_NAME, "Key": key, "ContentType": content_type},
        ExpiresIn=URL_EXPIRY_SECONDS,
    )
    return response(200, {"docId": doc_id, "key": key, "uploadUrl": upload_url,
                          "expiresIn": URL_EXPIRY_SECONDS})


def _summary(item):
    text = item.get("text", "")
    return {
        "docId": item["docId"],
        "filename": item.get("filename", ""),
        "status": item.get("status", "UNKNOWN"),
        "attempts": item.get("attempts", 0),
        "createdAt": item.get("createdAt"),
        "uploadedAt": item.get("uploadedAt"),
        "startedAt": item.get("startedAt"),
        "processedAt": item.get("processedAt"),
        "ocrMs": item.get("ocrMs"),
        "wordCount": item.get("wordCount"),
        "lastError": item.get("lastError", ""),
        "lang": item.get("lang", "eng"),
        "language": item.get("language", ""),
        "confidence": item.get("confidence"),
        "quality": item.get("quality", ""),
        "docType": item.get("docType", ""),
        "docTypeLabel": item.get("docTypeLabel", ""),
        "nextDate": item.get("nextDate", ""),
        "deadlineCount": item.get("deadlineCount", 0),
        "preview": text[:PREVIEW_CHARS],
    }


def list_documents(event, context):
    """One Query on the UserDocs index: this user's documents, newest first."""
    uid = user_id(event)
    if not uid:
        return unauthorised()
    params = event.get("queryStringParameters") or {}
    query = (params.get("q") or "").strip().lower()

    kwargs = {
        "IndexName": USER_DOCS_INDEX,
        "KeyConditionExpression": Key("userId").eq(uid),
        "ScanIndexForward": False,
    }
    if query:
        kwargs["FilterExpression"] = (
            Attr("textLower").contains(query) | Attr("filenameLower").contains(query)
        )

    items = []
    while len(items) < 200:
        page = table.query(**kwargs)
        items.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    return response(200, {"count": len(items), "query": query,
                          "documents": [_summary(i) for i in items[:200]]})


def get_document(event, context):
    uid = user_id(event)
    if not uid:
        return unauthorised()
    doc_id = (event.get("pathParameters") or {}).get("docId", "")
    if not re.fullmatch(r"[a-f0-9]{32}", doc_id):
        return response(400, {"error": "Invalid document id."})

    item = table.get_item(Key={"docId": doc_id}).get("Item")
    if not item or item.get("userId") != uid:  # someone else's document looks like a missing one
        return response(404, {"error": "Document not found."})

    result = _summary(item)
    result["text"] = item.get("text", "")
    result["dates"] = item.get("dates", [])
    result["amounts"] = item.get("amounts", [])
    result["rooms"] = item.get("rooms", [])
    result["lowConfidenceWords"] = item.get("lowConfidenceWords", 0)
    return response(200, result)


# ------------------------------------------------------------ deadlines

DEADLINE_ID = re.compile(r"(\d{4}-\d{2}-\d{2})_([a-f0-9]{32})_(\d{1,3})")


def deadline_id(sort_key):
    """URL-safe id for a Deadlines item: '<date>#<docId>#<n>' becomes '<date>_<docId>_<n>'."""
    return sort_key.replace("#", "_")


def list_deadlines(event, context):
    """One Query on the user's partition: everything dated today or later, in date order."""
    uid = user_id(event)
    if not uid:
        return unauthorised()
    page = deadlines_table.query(
        KeyConditionExpression=Key("pk").eq(deadline_partition(uid)) & Key("sk").gte(today_ist()),
        Limit=50,
    )
    items = []
    for i in page.get("Items", []):
        item = {k: i.get(k, "") for k in ("date", "time", "kind", "title", "docId",
                                           "filename", "docType", "docTypeLabel")}
        item["id"] = deadline_id(i["sk"])
        items.append(item)
    return response(200, {"today": today_ist(), "count": len(items), "deadlines": items})


def delete_deadline(event, context):
    """DELETE /deadlines/{deadlineId}: remove one event from the user's Coming up list.
    The document itself and its text are kept."""
    uid = user_id(event)
    if not uid:
        return unauthorised()
    raw = (event.get("pathParameters") or {}).get("deadlineId", "")
    match = DEADLINE_ID.fullmatch(raw)
    if not match:
        return response(400, {"error": "Invalid deadline id."})
    sort_key = "#".join(match.groups())
    try:
        deadlines_table.delete_item(
            Key={"pk": deadline_partition(uid), "sk": sort_key},
            ConditionExpression="attribute_exists(sk)",
        )
    except deadlines_table.meta.client.exceptions.ConditionalCheckFailedException:
        return response(404, {"error": "That event was already removed."})
    return response(200, {"removed": raw})


# ------------------------------------------------------------ profile

def _find_subscription(email):
    """The SNS email subscription for this address, if any: (arn, confirmed)."""
    if not TOPIC_ARN or not email:
        return None, False
    kwargs = {"TopicArn": TOPIC_ARN}
    while True:
        page = sns.list_subscriptions_by_topic(**kwargs)
        for sub in page.get("Subscriptions", []):
            if sub.get("Protocol") == "email" and sub.get("Endpoint", "").lower() == email.lower():
                arn = sub.get("SubscriptionArn", "")
                return arn, arn.startswith("arn:")
        if not page.get("NextToken"):
            return None, False
        kwargs["NextToken"] = page["NextToken"]


def _alert_status(profile):
    if not profile.get("alertsOn"):
        return "off"
    arn, confirmed = _find_subscription(profile.get("email", ""))
    if confirmed:
        return "confirmed"
    return "pending" if arn else "missing"


def _subscribe(uid, email):
    """One email subscription per user. Its filter policy only lets through messages
    for this user that should notify (new document with a deadline, or a reminder)."""
    if not TOPIC_ARN:
        return
    sns.subscribe(
        TopicArn=TOPIC_ARN,
        Protocol="email",
        Endpoint=email,
        Attributes={
            "FilterPolicyScope": "MessageAttributes",
            "FilterPolicy": json.dumps({"userId": [uid], "notify": ["true"]}),
        },
        ReturnSubscriptionArn=True,
    )


def _default_profile(c):
    email = c.get("email", "")
    return {
        "userId": c.get("sub", ""),
        "email": email,
        "name": c.get("name") or (email.split("@")[0] if email else ""),
        "branch": "",
        "year": "",
        "alertsOn": False,
        "reminderDays": 0,
        "createdAt": now_iso(),
    }


def _profile_body(profile):
    out = {k: profile.get(k, "") for k in ("email", "name", "branch", "year", "createdAt")}
    out["alertsOn"] = bool(profile.get("alertsOn"))
    out["reminderDays"] = int(profile.get("reminderDays") or 0)
    out["alertStatus"] = _alert_status(profile)
    return out


def get_profile(event, context):
    c = claims(event)
    uid = c.get("sub", "")
    if not uid:
        return unauthorised()
    profile = profiles_table.get_item(Key={"userId": uid}).get("Item")
    if not profile:
        profile = _default_profile(c)
        profiles_table.put_item(Item=profile)
    elif c.get("email") and profile.get("email") != c["email"]:
        profile["email"] = c["email"]
        profiles_table.put_item(Item=profile)
    return response(200, _profile_body(profile))


def update_profile(event, context):
    c = claims(event)
    uid = c.get("sub", "")
    if not uid:
        return unauthorised()
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        return response(400, {"error": "Request body must be JSON."})

    profile = profiles_table.get_item(Key={"userId": uid}).get("Item") or _default_profile(c)
    if c.get("email"):
        profile["email"] = c["email"]

    if "name" in body:
        name = str(body["name"] or "").strip()
        if not 1 <= len(name) <= 60:
            return response(400, {"error": "Name must be 1 to 60 characters."})
        profile["name"] = name
    if "branch" in body:
        branch = str(body["branch"] or "").strip()
        if len(branch) > 40:
            return response(400, {"error": "Branch must be at most 40 characters."})
        profile["branch"] = branch
    if "year" in body:
        year = str(body["year"] or "").strip()
        if year not in ("", "1", "2", "3", "4", "5"):
            return response(400, {"error": "Year must be 1 to 5."})
        profile["year"] = year
    if "reminderDays" in body:
        try:
            days = int(body["reminderDays"])
        except (TypeError, ValueError):
            days = -1
        if days not in REMINDER_DAYS:
            return response(400, {"error": "Reminder must be 0, 1, 2, 3 or 7 days."})
        profile["reminderDays"] = days
    if "alertsOn" in body:
        profile["alertsOn"] = bool(body["alertsOn"])

    profile["updatedAt"] = now_iso()
    profiles_table.put_item(Item=profile)

    # Turning alerts on (or asking again) subscribes the email; AWS sends a confirmation link.
    if profile.get("alertsOn") and profile.get("email"):
        _, confirmed = _find_subscription(profile["email"])
        if not confirmed:
            _subscribe(uid, profile["email"])

    return response(200, _profile_body(profile))
