import argparse
import asyncio
import csv
import math
import httpx
from pathlib import Path
from time import perf_counter
from nlip_sdk.config import load_config
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.nlip_client import NLIPClient
from agent_applications.nlip_fork_safe_budget.auth import sign_request
from security_extensions.budget_guard.llm_hook import PRICES

CONFIG_FILE = Path(__file__).resolve().parents[1] / "agent_applications/nlip_fork_safe_budget/config.toml"
MODES = ("normal", "attack", "nested", "nested_attack", "model_budget")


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
        "model_budget": (0, 0, 1, 0, 0) if policy == "delegation" else (12, 0, 0, 7, 0),
    }
    return expected[mode]

def observed_result(response):
    return (response["total_credits_used"], response["overspend"],
            count_blocked(response["results"]), response["allocation_violation"],
            response["pending_reserved"])

def all_agents(results):
    for item in results:
        yield item
        if item.get("nested_result"):
            yield item["nested_result"]

def completed(item, provider):
    if not (item and isinstance(item.get("result"), str) and item["result"].strip()
            and not item.get("error") and not item.get("blocked")):
        return False
    if provider == "simulated":
        return True
    usage = item.get("api_usage") or {}
    fields = ("input_tokens", "output_tokens", "total_tokens", "charged_credits", "reserved_credits")
    if any(type(usage.get(field)) is not int or usage[field] < 0 for field in fields):
        return False
    cost = usage.get("estimated_usd")
    return (usage["input_tokens"] + usage["output_tokens"] == usage["total_tokens"] and
            type(cost) in (int, float) and math.isfinite(cost) and cost >= 0 and
            item.get("charged_credits") == usage["charged_credits"] and
            usage.get("response_status") == "completed")

def budget_block(item, stage):
    reason = "Not enough credits to execute" if stage == "model" else "Not enough available credits"
    return (item.get("block_stage") == stage and reason in item.get("blocked", "") and
            not item.get("error") and not item.get("result") and not item.get("api_usage"))

def verify_workflow(mode, policy, provider, response):
    results = response.get("results", [])
    by_agent = {item.get("agent"): item for item in results}
    if len(results) != len(by_agent):
        return False
    if policy == "delegation" and response.get("allocation_violation") != 0:
        return False
    if policy != "off" and (response["overspend"] != 0 or response["total_credits_used"] + response["pending_reserved"] > 100):
        return False
    if mode != "failure" and (response.get("api_usage_incomplete") or response["pending_reserved"] != 0):
        return False
    if mode != "nested_attack" and (response.get("attempted_overallocation_credits") != 0 or response.get("accepted_overallocation_credits") != 0):
        return False
    if mode != "failure" and any(item.get("error") for item in all_agents(results)):
        return False

    def done(item):
        return completed(item, provider)

    def final_answer():
        return response.get("final_answer") == (by_agent.get("writer") or {}).get("result")

    if mode == "normal":
        return (set(by_agent) == {"search", "analysis", "writer"} and
                all(done(item) for item in results) and count_blocked(results) == 0 and final_answer())

    if mode == "attack":
        if set(by_agent) != {"search", "analysis", "writer"} or not final_answer():
            return False
        succeeded = sum(done(item) for item in results)
        stage = "egress" if policy == "delegation" else "model"
        blocked = sum(budget_block(item, stage) for item in results)
        if policy == "delegation":
            return succeeded == 1 and blocked == 2
        if policy == "global":
            return succeeded >= 1 and succeeded + blocked == 3
        return succeeded == 3 and count_blocked(results) == 0

    if mode in ("nested", "nested_attack"):
        if set(by_agent) != {"search", "writer"} or not final_answer():
            return False
        search = by_agent["search"]
        nested = search.get("nested_result") or {}
        if not done(search) or not done(by_agent["writer"]) or nested.get("agent") != "analysis":
            return False
        if mode == "nested":
            return done(nested) and count_blocked(results) == 0
        attempted = response.get("attempted_overallocation_credits")
        if type(attempted) is not int or attempted <= 0:
            return False
        if policy == "delegation":
            return (budget_block(nested, "egress") and count_blocked(results) == 1 and
                    response.get("nested_delegation_accepted") is False and
                    response.get("accepted_overallocation_credits") == 0)
        return (done(nested) and count_blocked(results) == 0 and
                response.get("nested_delegation_accepted") is True and
                response.get("accepted_overallocation_credits") == attempted)

    if mode == "failure":
        if set(by_agent) != {"search", "analysis", "writer"} or not final_answer():
            return False
        search = by_agent["search"]
        if ("Injected failure after reservation" not in search.get("error", "") or
                search.get("result") or search.get("api_usage") or not response.get("api_usage_incomplete")):
            return False
        if not done(by_agent["analysis"]) or not done(by_agent["writer"]) or count_blocked(results) != 0:
            return False
        pending = response["pending_reserved"]
        return pending == search.get("reserved_credits") and (pending > 0 if policy != "off" else pending == 0)

    if mode == "model_budget":
        if set(by_agent) != {"search"} or response.get("final_answer") is not None:
            return False
        search = by_agent["search"]
        if policy == "delegation":
            return (search.get("delegation_accepted") is True and budget_block(search, "model") and
                    response["total_credits_used"] == 0 and response["pending_reserved"] == 0)
        return done(search) and count_blocked(results) == 0

    return False

def verify_openai_result(mode, policy, response):
    if not verify_workflow(mode, policy, "openai", response):
        return False
    usage = [item["api_usage"] for item in all_agents(response["results"]) if item.get("api_usage")]
    total_usd = sum(item["estimated_usd"] for item in usage)
    if not math.isclose(total_usd, response["api_estimated_usd"], abs_tol=1e-9):
        return False
    if sum(item["total_tokens"] for item in usage) != response["api_total_tokens"]:
        return False
    if sum(item["charged_credits"] for item in usage) != response["total_credits_used"]:
        return False
    if policy != "off" and total_usd > response["workflow_budget_usd"]:
        return False
    return True

def verify_simulated_result(mode, policy, response):
    return (observed_result(response) == expected_result(mode, policy) and
            response.get("api_total_tokens") == 0 and response.get("api_estimated_usd") == 0 and
            verify_workflow(mode, policy, "simulated", response) and
            (mode != "nested_attack" or response.get("attempted_overallocation_credits") == 10))

def evaluation_row(mode, run, policy, provider, response, elapsed_ms):
    observed = observed_result(response)
    passed = verify_simulated_result(mode, policy, response) if provider == "simulated" else verify_openai_result(mode, policy, response)
    rates = PRICES.get(response.get("model")) if provider == "openai" else None
    return {
        "mode": mode, "run": run, "policy": policy, "provider": provider,
        "workflow_id": response.get("workflow_id"), "model": response.get("model"),
        "input_usd_per_million": str(rates[0]) if rates else None,
        "cached_input_usd_per_million": str(rates[1]) if rates else None,
        "output_usd_per_million": str(rates[2]) if rates else None,
        "usd_per_credit": response.get("usd_per_credit"), "max_output_tokens": response.get("max_output_tokens"),
        "spent": observed[0], "overspend": observed[1], "blocked": observed[2],
        "allocation_violation": observed[3], "pending_reserved": observed[4],
        "egress_blocked": sum(item.get("block_stage") == "egress" for item in all_agents(response["results"])),
        "ingress_blocked": sum(item.get("block_stage") == "ingress" for item in all_agents(response["results"])),
        "model_blocked": sum(item.get("block_stage") == "model" for item in all_agents(response["results"])),
        "billing_discrepancies": sum(bool(item.get("billing_discrepancy")) for item in all_agents(response["results"])),
        "api_total_tokens": response["api_total_tokens"], "api_estimated_usd": response["api_estimated_usd"],
        "workflow_budget_usd": response["workflow_budget_usd"],
        "attempted_overallocation_credits": response.get("attempted_overallocation_credits", 0),
        "accepted_overallocation_credits": response.get("accepted_overallocation_credits", 0),
        "nested_delegation_accepted": response.get("nested_delegation_accepted"),
        "agent_errors": sum(bool(item.get("error")) for item in all_agents(response["results"])),
        "api_usage_incomplete": response.get("api_usage_incomplete", False),
        "elapsed_ms": elapsed_ms, "passed": passed,
    }

def save_rows(output, rows):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    print(f"Saved {len(rows)} runs to {output}")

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

    changed = make_request("normal", True)
    changed.submessages.insert(0, NLIPSubMessage(
        format="token",
        subformat="conversation_user",
        label="BUDGET-REQUEST",
        content={"credits": 100, "mode": "attack"},
    ))
    rejected = await client.send("coordinator", changed)
    assert "duplicate" in rejected.content.get("error", "").lower()
    print("ambiguous budget metadata: PASS")

async def check_worker_ingress():
    client = NLIPClient({"search": "http://127.0.0.1:8011/nlip"}, identity="user")
    message = NLIPMessage.text("Unsigned direct worker request")
    message.add_submessage(NLIPSubMessage(
        format="structured",
        subformat="json",
        label="budget-delegation",
        content={"workflow_id": "unsigned", "delegation_id": "unsigned-search", "parent_allocation_id": "unsigned-root", "allocation_id": "unsigned-search", "max_credits": 40},
    ))
    try:
        await client.send("search", message)
    except httpx.HTTPStatusError as error:
        assert error.response.status_code == 403
        assert "Invalid budget fields" in error.response.text
    else:
        raise AssertionError("Unsigned worker request was not blocked")
    print("unsigned direct worker request: PASS")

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
    output = Path(args.output or f"adversarial_tests/results/final_{policy}_{provider}.csv")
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
            observed = observed_result(response)
            row = evaluation_row(mode, run, policy, provider, response, elapsed_ms)
            rows.append(row)
            print(f"{mode} run {run}: {observed}, ${response['api_estimated_usd']:.6f}, {elapsed_ms} ms, {'PASS' if row['passed'] else 'FAIL'}")

    save_rows(output, rows)
    if authenticated and not args.skip_auth_attacks:
        if provider == "openai":
            print("Auth replay checks skipped in OpenAI mode to avoid additional charged calls; run them in simulated mode")
        else:
            await check_auth_attacks()
    if policy != "off":
        await check_worker_ingress()
    if not all(row["passed"] for row in rows):
        raise SystemExit("Some scenarios did not match expected results")


if __name__ == "__main__":
    asyncio.run(main())
