#!/usr/bin/env bash
# Local files only. Nothing here connects to either board.
set -euo pipefail
cd "$(dirname "$0")/../.."
pg/prepare.sh
pg/reference.sh
# Baseline IDF ABI and partitions, also retains the first experiment.
pg/idf.sh -DP4_FULL=OFF build
python3 pg/full/build.py --force
uv run --no-project --with unicorn==2.1.4 python pg/full/rv.py boot setup
pg/full/fast.sh
python3 pg/full/verify.py
