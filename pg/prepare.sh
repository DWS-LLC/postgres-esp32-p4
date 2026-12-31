#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .pg
cd .pg
name=postgresql-16.13
archive=$name.tar.bz2
if [[ ! -f $archive ]]; then
    curl --fail --location --retry 3 "https://ftp.postgresql.org/pub/source/v16.13/$archive" -o "$archive.part"
    mv "$archive.part" "$archive"
fi
echo "dc2ddbbd245c0265a689408e3d2f2f3f9ba2da96bd19318214b313cdd9797287  $archive" | shasum -a 256 -c -
[[ -d $name ]] || tar xjf "$archive"
cd "$name"
if [[ ! -f GNUmakefile ]]; then
    ./configure --without-icu --without-readline --without-zlib --disable-nls --disable-spinlocks --disable-atomics --with-blocksize=4 CFLAGS="-Os -ffunction-sections -fdata-sections"
fi
make -C src/backend -j8 generated-headers
make -C src/common kwlist_d.h
python3 ../../pg/port.py
