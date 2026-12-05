import argparse
import json
from security_extensions.budget_guard.ledger import Ledger


def main():
    parser = argparse.ArgumentParser(description="Inspect reservations retained after an uncertain worker result")
    parser.add_argument("--workflow", default=None)
    parser.add_argument("--settle", metavar="OPERATION", default=None)
    parser.add_argument("--actual", type=int, default=None)
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    ledger = Ledger()

    if args.settle:
        if args.actual is None or not args.confirm:
            parser.error("--settle requires --actual and --confirm; verify provider usage before settling")
        ledger.settle(args.settle, args.actual)
        print(f"Settled {args.settle}: {args.actual} credits")
    else:
        for row in ledger.pending_operations(args.workflow):
            print(f"{row['operation']} | allocation={row['allocation']} | reserved={row['reserved']}")
        for row in ledger.billing_discrepancies(args.workflow):
            print("Billing discrepancy (external reconciliation required):")
            print(json.dumps(row, indent=2))


if __name__ == "__main__":
    main()
