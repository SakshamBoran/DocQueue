"""Shared helpers for the deployment and demo scripts."""

import argparse

import boto3

DEFAULT_STACK = "docqueue"
DEFAULT_REGION = "ap-southeast-2"


def base_parser(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--stack", default=DEFAULT_STACK, help="CloudFormation stack name")
    parser.add_argument("--region", default=DEFAULT_REGION, help="AWS region")
    return parser


def stack_outputs(stack, region):
    cfn = boto3.client("cloudformation", region_name=region)
    try:
        stacks = cfn.describe_stacks(StackName=stack)["Stacks"]
    except cfn.exceptions.ClientError as exc:
        raise SystemExit(f"Could not find stack '{stack}' in {region}: {exc}. "
                         "Did 'sam deploy' finish?") from exc
    return {o["OutputKey"]: o["OutputValue"] for o in stacks[0].get("Outputs", [])}
