#!/usr/bin/env python3
"""Run the reels ingest now instead of waiting for the next scheduled run (story 16.F6.1).

    run_reels_ingest.py                     ingest every active channel (dev)
    run_reels_ingest.py --env prod
    run_reels_ingest.py --task recheck      check every stored video again
    run_reels_ingest.py --task discover     keyword searches (spends about 4000 quota units)

A channel just added with manage_channels.py appears in the app within minutes
after `run_reels_ingest.py`. The same thing without this script:

    aws lambda invoke --function-name knotify-reels-ingest-dev \
        --payload '{"task":"ingest"}' --cli-binary-format raw-in-base64-out out.json
"""

from __future__ import annotations

import argparse
import json
import sys

TASKS = ("ingest", "recheck", "discover")


def invocation(env: str, task: str) -> dict:
    """Arguments for lambda.invoke."""
    return {
        "FunctionName": f"knotify-reels-ingest-{env}",
        "InvocationType": "RequestResponse",
        "Payload": json.dumps({"task": task}).encode(),
    }


def run(env: str, task: str, lambda_client) -> int:
    response = lambda_client.invoke(**invocation(env, task))
    body = response["Payload"].read().decode()
    print(body)
    if response.get("FunctionError"):
        print(f"error: the function reported {response['FunctionError']}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str]) -> int:
    import boto3
    from botocore.config import Config

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", choices=("dev", "prod"), default="dev")
    parser.add_argument("--task", choices=TASKS, default="ingest")
    parser.add_argument("--region", default="eu-central-1")
    args = parser.parse_args(argv)
    # The function may run up to 300 s; do not give up (or retry, which would start a second run) early.
    config = Config(read_timeout=310, retries={"max_attempts": 0})
    return run(args.env, args.task, boto3.client("lambda", region_name=args.region, config=config))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
