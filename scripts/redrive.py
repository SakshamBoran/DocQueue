"""Inspect the dead letter queue and move its messages back for reprocessing.

Usage:
    python scripts/redrive.py status   # message counts in both queues
    python scripts/redrive.py start    # move DLQ messages back to the main queue
"""

import boto3

from common import base_parser, stack_outputs


def counts(sqs, url):
    attrs = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=[
        "ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"])["Attributes"]
    return int(attrs["ApproximateNumberOfMessages"]), int(attrs["ApproximateNumberOfMessagesNotVisible"])


def main():
    parser = base_parser(__doc__)
    parser.add_argument("action", choices=["status", "start"])
    args = parser.parse_args()

    out = stack_outputs(args.stack, args.region)
    sqs = boto3.client("sqs", region_name=args.region)

    for label, url in (("Main queue", out["QueueUrl"]), ("Dead letter queue", out["DeadLetterQueueUrl"])):
        visible, in_flight = counts(sqs, url)
        print(f"{label:18} visible={visible:<4} in-flight={in_flight}")

    if args.action == "start":
        visible, _ = counts(sqs, out["DeadLetterQueueUrl"])
        if visible == 0:
            print("Nothing to redrive.")
            return
        task = sqs.start_message_move_task(SourceArn=out["DeadLetterQueueArn"],
                                           DestinationArn=out["QueueArn"])
        print(f"Redrive started (task {task['TaskHandle'][:24]}…). "
              "Make sure FAIL_MODE is off, then watch the documents finish in the UI.")


if __name__ == "__main__":
    main()
