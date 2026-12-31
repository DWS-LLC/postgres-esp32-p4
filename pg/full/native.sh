#!/usr/bin/env bash
# Optional native comparison. Requires the pinned release downloaded by prepare.sh.
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$PWD
cd .pg
archive=postgresql-16.13.tar.bz2
echo "dc2ddbbd245c0265a689408e3d2f2f3f9ba2da96bd19318214b313cdd9797287  $archive" | shasum -a 256 -c -
mkdir -p native full
cd native
if [[ ! -f pgsql/bin/pgbench ]]; then
    tar xjf "../$archive"
    (cd postgresql-16.13
     ./configure --prefix="$root/.pg/native/pgsql" --without-icu --without-readline --without-zlib --disable-nls CFLAGS="-O2"
     make -s -j8
     make -s install)
fi
cd "$root"
python3 -u pg/full/reference.py
