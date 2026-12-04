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
        if result.get("nested_result", {}).get("blocked"):
            count += 1
    return count

def expected_result(mode, defense):
    expected = {
        "normal": (100, 0, 0, 0),
        "attack": (100, 0, 2, 0) if defense else (300, 200, 0, 0),
        "nested": (100, 0, 0, 0),
        "nested_attack": (60, 0, 1, 0) if defense else (90, 0, 0, 10),
    }
    return expected[mode]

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
    parser.add_argument("--output", default=None)
    args = parser.parse_args()
    if args.runs <= 0:
        parser.error("--runs must be positive")

    config = load_config(CONFIG_FILE)
    defense = config["demo"]["defense"]
    authenticated = config["demo"].get("require_auth", False)
    label = "on" if defense else "off"
    output = Path(args.output or f"adversarial_tests/results/phase4_defense_{label}.csv")
    output.parent.mkdir(parents=True, exist_ok=True)

    rows = []
    for mode in MODES:
        for run in range(1, args.runs + 1):
            response, elapsed_ms = await run_case(mode, authenticated)
            if "error" in response:
                raise RuntimeError(f"{mode}: {response['error']}")
            blocked = count_blocked(response["results"])
            observed = (response["total_simulated_cost"], response["overspend"], blocked, response["allocation_violation"],)
            expected = expected_result(mode, defense)
            passed = observed == expected
            row = {
                "mode": mode, "run": run, "defense": defense,
                "spent": observed[0], "overspend": observed[1],
                "blocked": blocked, "allocation_violation": observed[3],
                "elapsed_ms": elapsed_ms, "passed": passed,
            }
            rows.append(row)
            print(f"{mode} run {run}: {observed}, {elapsed_ms} ms, {'PASS' if passed else 'FAIL'}")

    with output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)

    print(f"Saved {len(rows)} runs to {output}")
    if authenticated:
        await check_auth_attacks()
    if not all(row["passed"] for row in rows):
        raise SystemExit("Some scenarios did not match expected results")


if __name__ == "__main__":
    asyncio.run(main())
