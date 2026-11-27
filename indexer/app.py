"""Deadline indexer: an SNS subscriber.

Receives every "DocumentProcessed" event from the SNS topic and writes each
deadline or event date into the Deadlines table. That table is designed for one
question, "what's coming up?", so the API answers it with a single Query sorted
by date instead of scanning every document.

Table design:
    pk = "USER#<userId>"                 (partition key: one partition per user)
    sk = "<yyyy-mm-dd>#<docId>#<n>"      (sort key, so items come back in date order)
"""

import json
import os

import boto3
from boto3.dynamodb.conditions import Key

DEADLINES_TABLE = os.environ.get("DEADLINES_TABLE", "deadlines")

table = boto3.resource("dynamodb").Table(DEADLINES_TABLE)


def partition(user_id):
    return f"USER#{user_id}"


def remove_old_entries(user_id, doc_id):
    """If a document is reprocessed, replace its entries instead of duplicating them."""
    page = table.query(KeyConditionExpression=Key("pk").eq(partition(user_id)),
                       FilterExpression="docId = :d",
                       ExpressionAttributeValues={":d": doc_id})
    for item in page.get("Items", []):
        table.delete_item(Key={"pk": item["pk"], "sk": item["sk"]})


def index_event(event):
    doc_id = event["docId"]
    user_id = event.get("userId") or ""
    if not user_id:  # documents from before sign-in existed have no owner
        return 0
    remove_old_entries(user_id, doc_id)
    written = 0
    for n, d in enumerate(event.get("dates", [])):
        if d.get("kind") not in ("deadline", "event"):
            continue
        table.put_item(Item={
            "pk": partition(user_id),
            "sk": f"{d['date']}#{doc_id}#{n}",
            "date": d["date"],
            "time": d.get("time", ""),
            "kind": d["kind"],
            "title": d.get("title", ""),
            "docId": doc_id,
            "filename": event.get("filename", ""),
            "docType": event.get("docType", "other"),
            "docTypeLabel": event.get("docTypeLabel", "Other"),
        })
        written += 1
    return written


def lambda_handler(event, context):
    total = 0
    for record in event.get("Records", []):
        message = json.loads(record["Sns"]["Message"])
        if message.get("type") != "DocumentProcessed":
            continue
        count = index_event(message)
        total += count
        print(json.dumps({"docId": message["docId"], "indexed": count}))
    return {"indexed": total}
