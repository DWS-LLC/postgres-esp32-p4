#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
pg/idf.sh -B build-fast -DSDKCONFIG="$PWD/.pg/full/sdkconfig.fast" \
  "-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;pg/full/speed.defaults" -DP4_FULL=ON reconfigure build
