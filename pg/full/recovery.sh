#!/usr/bin/env bash
# Build the management-only recovery application. No board access.
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p .pg/full
pg/idf.sh -B build-recovery -DP4_RECOVERY=ON -DP4_FULL=OFF \
    -DSDKCONFIG="$PWD/.pg/full/sdkconfig.recovery" reconfigure build
