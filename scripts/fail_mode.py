"""Turn the worker's simulated failure on or off (for the fault-tolerance demo).

Usage:
    python scripts/fail_mode.py on
    python scripts/fail_mode.py off
    python scripts/fail_mode.py status
"""

import boto3

from common import base_parser, stack_outputs


def main():
    parser = base_parser(__doc__)
    parser.add_argument("mode", choices=["on", "off", "status"])
    args = parser.parse_args()

    fn = stack_outputs(args.stack, args.region)["WorkerFunctionName"]
    lam = boto3.client("lambda", region_name=args.region)
    env = lam.get_function_configuration(FunctionName=fn).get("Environment", {}).get("Variables", {})

    if args.mode == "status":
        print(f"FAIL_MODE is {env.get('FAIL_MODE', 'false')} on {fn}")
        return

    env["FAIL_MODE"] = "true" if args.mode == "on" else "false"
    lam.update_function_configuration(FunctionName=fn, Environment={"Variables": env})
    lam.get_waiter("function_updated_v2").wait(FunctionName=fn)
    print(f"FAIL_MODE set to {env['FAIL_MODE']} on {fn}")
    if args.mode == "on":
        print("Upload a document now. It will fail, reappear in the queue after the "
              "visibility timeout (360 s), and move to the dead letter queue after 3 attempts.")


if __name__ == "__main__":
    main()
