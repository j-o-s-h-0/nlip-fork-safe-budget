import argparse
import asyncio
import csv
from pathlib import Path
from statistics import mean, median
from tempfile import TemporaryDirectory
from time import perf_counter
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.nlip_security_extensions import EnforcementPoint, SecurityAction, SecurityEvent
from security_extensions.budget_guard.extension import BudgetExtension


class Session:
    id = "benchmark-session"
    peer = "search"


def event(message, point, sender, recipient, component):
    return SecurityEvent(
        point=point, message=message, session=Session(),
        local_entity=sender, peer=recipient, component=component,
    )

async def benchmark(policy, runs):
    samples = []
    with TemporaryDirectory() as directory:
        key = Path(directory) / "key"
        key.write_text("benchmark-only-secret")
        guard = BudgetExtension(Path(directory) / "budget.db", key, policy=policy)
        for i in range(runs):
            workflow = f"wf{i}"
            guard.ledger.create_root(workflow, 100)
            message = NLIPMessage.text("Research a topic")
            message.add_submessage(NLIPSubMessage(
                format="structured", subformat="json", label="budget-delegation",
                content={
                    "workflow_id": workflow, "delegation_id": f"{workflow}-search",
                    "parent_allocation_id": f"{workflow}-root", "allocation_id": f"{workflow}-search",
                    "max_credits": 40,
                },
            ))
            start = perf_counter()
            outgoing = await guard.evaluate(event(message, EnforcementPoint.EGRESS, "coordinator", "search", "client"))
            assert outgoing.action == SecurityAction.REPLACE
            incoming = await guard.evaluate(event(outgoing.message, EnforcementPoint.INGRESS, "search", None, "server"))
            assert incoming.action == SecurityAction.ALLOW
            allocation = f"{workflow}-root" if policy == "global" else f"{workflow}-search"
            guard.ledger.reserve(allocation, f"{workflow}-operation", 40)
            guard.ledger.settle(f"{workflow}-operation", 40)
            samples.append(round((perf_counter() - start) * 1000, 4))
    return samples

async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=100)
    parser.add_argument("--output", default="adversarial_tests/results/phase5_guard_benchmark.csv")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    rows = []
    for policy in ("delegation", "global"):
        samples = await benchmark(policy, args.runs)
        sorted_values = sorted(samples)
        p95 = sorted_values[max(0, int(len(samples) * 0.95) - 1)]
        print(f"{policy}: mean={mean(samples):.3f} ms, median={median(samples):.3f} ms, p95={p95:.3f} ms")
        rows.extend({"policy": policy, "run": i, "elapsed_ms": value} for i, value in enumerate(samples, 1))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=("policy", "run", "elapsed_ms"))
        writer.writeheader()
        writer.writerows(rows)
    print(f"Saved {len(rows)} measurements to {output}")


if __name__ == "__main__":
    asyncio.run(main())
