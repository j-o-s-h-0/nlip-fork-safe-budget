import argparse
import csv
from collections import defaultdict
from pathlib import Path
from statistics import mean
import matplotlib.pyplot as plt


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", nargs="?", default="adversarial_tests/results")
    parser.add_argument("--prefix", default="final", choices=("phase5", "final"))
    args = parser.parse_args()
    groups = defaultdict(list)
    for path in Path(args.directory).glob(f"{args.prefix}_*_simulated.csv"):
        with path.open(newline="", encoding="utf-8") as file:
            for row in csv.DictReader(file):
                if row["mode"] in ("normal", "nested"):
                    groups[(row["mode"], row["policy"])].append(float(row["elapsed_ms"]))
    if not groups:
        raise SystemExit("No matching simulated results found")

    labels = [f"{mode}\n{policy}" for mode, policy in sorted(groups)]
    averages = [mean(groups[key]) for key in sorted(groups)]
    plt.figure(figsize=(10, 5))
    plt.bar(labels, averages)
    plt.ylabel("Mean end-to-end latency (ms)")
    plt.title("Legitimate NLIP workflows by budget policy")
    plt.tight_layout()
    output = Path(args.directory) / f"{args.prefix}_latency.png"
    plt.savefig(output, dpi=160)
    print(f"Saved {output}")


if __name__ == "__main__":
    main()
