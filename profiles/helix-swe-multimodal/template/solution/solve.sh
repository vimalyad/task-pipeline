#!/bin/bash
set -euo pipefail

SOLUTION_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
git -C /app apply --whitespace=nowarn --verbose "$SOLUTION_DIR/gold_patch.diff"
