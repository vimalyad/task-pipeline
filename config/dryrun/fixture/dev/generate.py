"""Seeded generator for the dry-run fixture's cases (python dev/generate.py OUT_DIR): lists of integers and their exact sums."""
import json
import random
import sys
from pathlib import Path

SEED = 20261128
SIZES = {"single": 1, "small": 7, "negative": 9, "wide": 40, "large": 400}


def main(out: Path):
    rng = random.Random(SEED)
    for name, n in SIZES.items():
        values = [rng.randint(-10 ** 6, 10 ** 6) for _ in range(n)]
        for sub, obj in (("input", {"values": values}), ("truth", {"sum": sum(values)})):
            (out / sub).mkdir(parents=True, exist_ok=True)
            (out / sub / f"{name}.json").write_text(json.dumps(obj))


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "generated"))
