import argparse
from pathlib import Path

from generator.build import generate

parser = argparse.ArgumentParser(prog="generator",
                                 description="Write synthetic data/ files.")
parser.add_argument("--out", type=Path, default=Path("data"))
args = parser.parse_args()
generate(args.out)
print(f"data written to {args.out}/ (see MANIFEST.sha256)")
