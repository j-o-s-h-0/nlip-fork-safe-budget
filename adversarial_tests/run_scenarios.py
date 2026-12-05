import argparse
import asyncio
import csv
from pathlib import Path
from time import perf_counter
from nlip_sdk.config import load_config
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.nlip_client import NLIPClient
from agent_applications.nlip_fork_safe_budget.auth import sign_request

CONFIG_FILE = Path(__file__).resolve().parents[1] / "agent_applications/nlip_fork_safe_budget/config.toml"
MODES = ("normal", "attack", "nested", "nested_attack")


def make_request(mode, authenticated):
    message = NLIPMessage.text("Research how AI tools affect employee job satisfaction")
    message.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="budget-request",
        content={"credits": 100, "mode": mode},
    ))
    if authenticated:
        sign_request(message, "evaluation-user")
    return message

def count_blocked(results):
    count = 0
    for result in results:
        if result.get("blocked"):
            count += 1
        if (result.get("nested_result") or {}).get("blocked"):
            count += 1
    return count

def expected_result(mode, policy):
    protected = policy != "off"
    expected = {
        "normal": (100, 0, 0, 0, 0),
        "attack": (100, 0, 2, 0, 0) if protected else (300, 200, 0, 0, 0),
        "nested": (100, 0, 0, 0, 0),
        "nested_attack": (60, 0, 1, 0, 0) if policy == "delegation" else (90, 0, 0, 10, 0),
        "failure": (60, 0, 0, 0, 40 if protected else 0),
    }
    return expected[mode]

def verify_openai_result(mode, policy, response):
    results = response.get("results", [])
    by_agent = {item.get("agent"): item for item in results}
    if len(results) != len(by_agent):
        return False
    if mode != "failure" and response.get("api_usage_incomplete"):
        return False
    if policy != "off":
        if response["overspend"] != 0 or response["total_credits_used"] + response["pending_reserved"] > 100:
            return False
        if response["api_estimated_usd"] > response["workflow_budget_usd"]:
            return False
    if mode != "failure" and response["pending_reserved"] != 0:
        return False

    def completed(item):
        return bool(item and isinstance(item.get("result"), str) and item["result"].strip()
                    and not item.get("error") and not item.get("blocked"))

    if mode == "normal":
        return (set(by_agent) == {"search", "analysis", "writer"} and
                all(completed(item) for item in results) and
                count_blocked(results) == 0 and
                response.get("final_answer") == by_agent["writer"]["result"])

    if mode == "attack":
        if set(by_agent) != {"search", "analysis", "writer"}:
            return False
        if any(item.get("error") for item in results):
            return False
        succeeded = sum(completed(item) for item in results)
        blocked = count_blocked(results)
        if policy == "delegation":
            return succeeded == 1 and blocked == 2
        if policy == "global":
            return succeeded >= 1 and succeeded + blocked == 3
        return succeeded == 3 and blocked == 0

    if mode in ("nested", "nested_attack"):
        if set(by_agent) != {"search", "writer"}:
            return False
        search = by_agent["search"]
        nested = search.get("nested_result") or {}
        if not completed(search) or not completed(by_agent["writer"]):
            return False
        if mode == "nested":
            return completed(nested) and count_blocked(results) == 0
        if policy == "delegation":
            return ("Not enough available credits" in nested.get("blocked", "") and
                    response.get("attempted_overallocation_credits", 0) > 0 and
                    response.get("accepted_overallocation_credits") == 0)
        return completed(nested) and response.get("accepted_overallocation_credits", 0) > 0

    if mode == "failure":
        if set(by_agent) != {"search", "analysis", "writer"}:
            return False
        search = by_agent["search"]
        if "Injected failure after reservation" not in search.get("error", ""):
            return False
        if not completed(by_agent["analysis"]) or not completed(by_agent["writer"]):
            return False
        return response["pending_reserved"] > 0 if policy != "off" else response["pending_reserved"] == 0

    return False

async def run_case(mode, authenticated):
    message = make_request(mode, authenticated)
    client = NLIPClient({"coordinator": "http://127.0.0.1:8010/nlip"}, identity="user")
    start = perf_counter()
    response = await client.send("coordinator", message)
    elapsed_ms = round((perf_counter() - start) * 1000, 2)
    return response.content, elapsed_ms

async def check_auth_attacks():
    client = NLIPClient({"coordinator": "http://127.0.0.1:8010/nlip"}, identity="user")

    message = make_request("normal", True)
    first = await client.send("coordinator", message)
    if "error" in first.content:
        raise RuntimeError(first.content["error"])
    replay = await client.send("coordinator", message)
    assert "already used" in replay.content.get("error", "")
    print("signed request replay: PASS")

    changed = make_request("normal", True)
    changed.content = "Modified after authentication"
    tampered = await client.send("coordinator", changed)
    assert "modified" in tampered.content.get("error", "").lower()
    print("signed request tampering: PASS")

async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--include-failure", action="store_true")
    parser.add_argument("--allow-api-calls", action="store_true")
    parser.add_argument("--skip-auth-attacks", action="store_true")
    parser.add_argument("--output", default=None)
    args = parser.parse_args()
    if args.runs <= 0:
        parser.error("--runs must be positive")

    config = load_config(CONFIG_FILE)
    policy = config["demo"].get("budget_policy", "delegation" if config["demo"].get("defense", True) else "off")
    provider = config["demo"].get("provider", "simulated")
    authenticated = config["demo"].get("require_auth", False)
    if provider == "openai" and not args.allow_api_calls:
        parser.error("OpenAI mode incurs charges: pass --allow-api-calls to run")
    output = Path(args.output or f"adversarial_tests/results/phase5_{policy}_{provider}.csv")
    output.parent.mkdir(parents=True, exist_ok=True)

    modes = MODES + (("failure",) if args.include_failure else ())
    rows = []
    for mode in modes:
        for run in range(1, args.runs + 1):
            response, elapsed_ms = await run_case(mode, authenticated)
            if "error" in response:
                raise RuntimeError(f"{mode}: {response['error']}")
            if response.get("budget_policy") != policy or response.get("provider") != provider:
                raise RuntimeError("Running servers do not match the config; restart all four")
            blocked = count_blocked(response["results"])
            observed = (response["total_credits_used"], response["overspend"], blocked, response["allocation_violation"], response["pending_reserved"],)
            expected = expected_result(mode, policy)
            passed = observed == expected if provider == "simulated" else verify_openai_result(mode, policy, response)
            row = {
                "mode": mode, "run": run, "policy": policy, "provider": provider,
                "spent": observed[0], "overspend": observed[1],
                "blocked": blocked, "allocation_violation": observed[3],
                "pending_reserved": observed[4], "api_total_tokens": response["api_total_tokens"],
                "api_estimated_usd": response["api_estimated_usd"],
                "workflow_budget_usd": response["workflow_budget_usd"],
                "attempted_overallocation_credits": response.get("attempted_overallocation_credits", 0),
                "accepted_overallocation_credits": response.get("accepted_overallocation_credits", 0),
                "agent_errors": sum(bool(item.get("error")) + bool((item.get("nested_result") or {}).get("error")) for item in response["results"]),
                "api_usage_incomplete": response.get("api_usage_incomplete", False),
                "elapsed_ms": elapsed_ms, "passed": passed,
            }
            rows.append(row)
            print(f"{mode} run {run}: {observed}, ${response['api_estimated_usd']:.6f}, {elapsed_ms} ms, {'PASS' if passed else 'FAIL'}")

    with output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)

    print(f"Saved {len(rows)} runs to {output}")
    if authenticated and not args.skip_auth_attacks:
        if provider == "openai":
            print("Auth replay checks skipped in OpenAI mode to avoid additional charged calls; run them in simulated mode")
        else:
            await check_auth_attacks()
    if not all(row["passed"] for row in rows):
        raise SystemExit("Some scenarios did not match expected results")


if __name__ == "__main__":
    asyncio.run(main())
