import argparse
import csv
from collections import defaultdict
from pathlib import Path
from statistics import mean, median


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", nargs="?", default="adversarial_tests/results")
    parser.add_argument("--prefix", default="final", choices=("phase5", "final"))
    args = parser.parse_args()

    groups = defaultdict(list)
    for path in Path(args.directory).glob(f"{args.prefix}_*_simulated.csv"):
        with path.open(newline="", encoding="utf-8") as file:
            for row in csv.DictReader(file):
                groups[(row["policy"], row["mode"])].append(row)

    if not groups:
        raise SystemExit("No matching simulated CSVs found")
    print("| Policy | Scenario | Runs | Mean ms | Median ms | Blocked | Allocation violation | Pass rate |")
    print("|---|---|---:|---:|---:|---:|---:|---:|")
    for (policy, mode), rows in sorted(groups.items()):
        elapsed = [float(row["elapsed_ms"]) for row in rows]
        blocked = mean(int(row["blocked"]) for row in rows)
        violated = mean(int(row["allocation_violation"]) for row in rows)
        success = sum(row["passed"].lower() == "true" for row in rows) / len(rows)
        print(f"| {policy} | {mode} | {len(rows)} | {mean(elapsed):.1f} | {median(elapsed):.1f} | {blocked:g} | {violated:g} | {success:.0%} |")


if __name__ == "__main__":
    main()
