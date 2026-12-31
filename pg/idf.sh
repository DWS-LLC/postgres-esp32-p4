#!/usr/bin/env bash
set -e
root=$(cd "$(dirname "$0")/.." && pwd)
if [[ -n ${P4_IDF_ENV:-} ]]; then
    source "$P4_IDF_ENV"
elif ! command -v idf.py >/dev/null; then
    echo "Activate ESP-IDF v5.5.7 or set P4_IDF_ENV to its export.sh" >&2
    exit 1
fi
cd "$root"
idf.py "$@"
