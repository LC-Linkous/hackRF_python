#!/bin/sh
# Build the real hackrf_transfer from a greatscottgadgets/hackrf checkout
# against fakelib.c. Used by the linux-real-tool CI job.
#
#   tests/realtool/build.sh <hackrf checkout> <output dir>
set -eu
src="$1/host/hackrf-tools/src/hackrf_transfer.c"
hdr="$1/host/libhackrf/src"
out="$2"
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$out"
tmp=$(mktemp -d)
# gnu11: releases before 2022 typedef their own bool, which C23 (the default
# in newer compilers) forbids
flags="-std=gnu11 -I$hdr -D_GNU_SOURCE -DTOOL_RELEASE=\"fake\" -DTOOL_VERSION=\"fake\" -w"
grep -q hackrf_m0_state "$hdr/hackrf.h" || flags="$flags -DFAKE_NO_M0"
eval cc $flags -c "$src" -o "$tmp/t.o"
eval cc $flags -c "$here/fakelib.c" -o "$tmp/f.o"
# every other libhackrf function the tool calls: succeed and do nothing
nm -u "$tmp/t.o" | awk '{print $NF}' | grep '^hackrf_' | sort -u > "$tmp/need"
nm "$tmp/f.o" | awk '$2 == "T" {print $3}' | sort > "$tmp/have"
comm -23 "$tmp/need" "$tmp/have" | sed 's/.*/int &(void) { return 0; }/' > "$tmp/rest.c"
cc -std=gnu11 -w -c "$tmp/rest.c" -o "$tmp/r.o"
cc "$tmp/t.o" "$tmp/f.o" "$tmp/r.o" -o "$out/hackrf_transfer" -lpthread -lm
rm -rf "$tmp"
echo "built $out/hackrf_transfer from $1"
