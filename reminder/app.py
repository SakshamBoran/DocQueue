"""Daily deadline reminders: a scheduled Lambda (Amazon EventBridge rule, 08:00 IST).

For every user who turned alerts on and chose "remind me N days before" on the
Profile page, it looks up that user's deadlines and events dated exactly N days
from today and, if there are any, publishes one reminder to the SNS topic.

The message carries userId and notify=true as message attributes, so only that
user's email subscription (filter policy: their userId + notify) delivers it.
The deadline indexer's filter (eventType = DocumentProcessed) ignores it.
"""

import json
import os
from datetime import datetime, timedelta, timezone

import boto3
from boto3.dynamodb.conditions import Attr, Key

PROFILES_TABLE = os.environ.get("PROFILES_TABLE", "profiles")
DEADLINES_TABLE = os.environ.get("DEADLINES_TABLE", "deadlines")
TOPIC_ARN = os.environ.get("TOPIC_ARN", "")
SITE_URL = os.environ.get("SITE_URL", "")
IST = timezone(timedelta(hours=5, minutes=30))

sns = boto3.client("sns")
_ddb = boto3.resource("dynamodb")
profiles = _ddb.Table(PROFILES_TABLE)
deadlines = _ddb.Table(DEADLINES_TABLE)


def today_ist():
    return datetime.now(IST).date()


def format_when(item):
    when = datetime.strptime(item["date"], "%Y-%m-%d").strftime("%a %d %b %Y")
    if item.get("time"):
        hour, minute = (int(x) for x in item["time"].split(":"))
        when += f", {hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"
    return when


def users_wanting_reminders():
    kwargs = {"FilterExpression": Attr("alertsOn").eq(True) & Attr("reminderDays").gt(0)}
    while True:
        page = profiles.scan(**kwargs)
        yield from page.get("Items", [])
        if "LastEvaluatedKey" not in page:
            return
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def due_on(user_id, day):
    page = deadlines.query(
        KeyConditionExpression=Key("pk").eq(f"USER#{user_id}") & Key("sk").begins_with(day))
    return page.get("Items", [])


def email_text(profile, items, days):
    when = "tomorrow" if days == 1 else f"in {days} days"
    name = profile.get("name") or "there"
    lines = [f"Hi {name},", "", f"You have {len(items)} item{'s' if len(items) != 1 else ''} due {when}:", ""]
    for i in items:
        tag = "DEADLINE" if i.get("kind") == "deadline" else "Event"
        lines.append(f"  - [{tag}] {format_when(i)}: {i.get('title', '')}")
        lines.append(f"    from {i.get('filename', 'a document')}")
    lines += ["", "You get this because reminders are on in your DocQueue profile."]
    if SITE_URL:
        lines.append(f"Open DocQueue: {SITE_URL}")
    return "\n".join(lines)


def send_reminder(profile, items, days):
    user_id = profile["userId"]
    event = {"type": "Reminder", "userId": user_id, "days": days,
             "items": [{k: i.get(k, "") for k in ("date", "time", "kind", "title", "docId")} for i in items]}
    sns.publish(
        TopicArn=TOPIC_ARN,
        Subject=f"[DocQueue] Reminder: {len(items)} due {'tomorrow' if days == 1 else f'in {days} days'}",
        MessageStructure="json",
        Message=json.dumps({"default": json.dumps(event), "email": email_text(profile, items, days)}),
        MessageAttributes={
            "eventType": {"DataType": "String", "StringValue": "Reminder"},
            "userId": {"DataType": "String", "StringValue": user_id},
            "notify": {"DataType": "String", "StringValue": "true"},
        },
    )


def lambda_handler(event, context):
    sent = 0
    today = today_ist()
    for profile in users_wanting_reminders():
        days = int(profile.get("reminderDays") or 0)
        target = (today + timedelta(days=days)).isoformat()
        items = due_on(profile["userId"], target)
        if items and TOPIC_ARN:
            send_reminder(profile, items, days)
            sent += 1
    print(json.dumps({"date": today.isoformat(), "remindersSent": sent}))
    return {"remindersSent": sent}
