#!/usr/bin/env bash
set -e
root=$(cd "$(dirname "$0")/.." && pwd)
source "${P4_IDF_ENV:-$HOME/p4-eth/env.sh}"
cd "$root"
idf.py "$@"
