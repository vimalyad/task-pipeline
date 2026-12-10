#!/bin/sh
set -eu
mkdir -p /app/output
cp "$(dirname "$0")/solve.py" /app/output/solve.py
