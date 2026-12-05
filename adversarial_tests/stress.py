import argparse
import asyncio
from statistics import mean, median
from nlip_sdk.config import load_config
from pathlib import Path
from .run_scenarios import run_case, expected_result, count_blocked, verify_openai_result, CONFIG_FILE


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workflows", type=int, default=10)
    parser.add_argument("--mode", choices=("normal", "attack", "nested", "nested_attack"), default="attack")
    parser.add_argument("--allow-api-calls", action="store_true")
    args = parser.parse_args()
    if args.workflows <= 0:
        parser.error("--workflows must be positive")
    config = load_config(CONFIG_FILE)
    policy = config["demo"].get("budget_policy", "delegation" if config["demo"].get("defense", True) else "off")
    provider = config["demo"].get("provider", "simulated")
    if provider == "openai" and not args.allow_api_calls:
        parser.error("OpenAI mode incurs charges: pass --allow-api-calls to run")
    authenticated = config["demo"].get("require_auth", False)

    results = await asyncio.gather(*(run_case(args.mode, authenticated) for _ in range(args.workflows)))
    workflow_ids = []
    elapsed = []
    failures = 0
    for response, elapsed_ms in results:
        if response.get("budget_policy") != policy or response.get("provider") != provider:
            raise RuntimeError("Running servers do not match the config")
        workflow_ids.append(response.get("workflow_id"))
        elapsed.append(elapsed_ms)
        observed = (
            response["total_credits_used"], response["overspend"],
            count_blocked(response["results"]), response["allocation_violation"],
            response["pending_reserved"],
        )
        passed = observed == expected_result(args.mode, policy) if provider == "simulated" else verify_openai_result(args.mode, policy, response)
        if not passed:
            failures += 1
            print(f"Unexpected result: {response['workflow_id']}, {observed}")

    if len(set(workflow_ids)) != args.workflows:
        raise RuntimeError("Duplicate workflow IDs")
    print(f"Policy: {policy}, workflows: {args.workflows}, mode: {args.mode}")
    print(f"Average latency: {mean(elapsed):.1f} ms; median: {median(elapsed):.1f} ms")
    print(f"Unexpected results: {failures}")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
