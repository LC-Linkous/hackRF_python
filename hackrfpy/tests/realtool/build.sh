#!/bin/sh
# Build the real hackrf_transfer from a greatscottgadgets/hackrf checkout
# against fakelib.c, and hackrf_sweep too where fftw3f is installed
# (libfftw3-dev), and the small tools hackrf_biast, hackrf_clock and
# hackrf_spiflash as far as the checkout has them. Used by the linux-real-tool CI job.
#
#   tests/realtool/build.sh <hackrf checkout> <output dir>
set -eu
hdr="$1/host/libhackrf/src"
out="$2"
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$out"
tmp=$(mktemp -d)
# gnu11: releases before 2022 typedef their own bool, which C23 (the default
# in newer compilers) forbids
flags="-std=gnu11 -I$hdr -D_GNU_SOURCE -DTOOL_RELEASE=\"fake\" -DTOOL_VERSION=\"fake\" -w ${CPPFLAGS:-}"
grep -q hackrf_m0_state "$hdr/hackrf.h" || flags="$flags -DFAKE_NO_M0"
grep -q hackrf_set_user_bias_t_opts "$hdr/hackrf.h" || flags="$flags -DFAKE_NO_BIAST"
eval cc $flags -c "$here/fakelib.c" -o "$tmp/f.o"
nm "$tmp/f.o" | awk '$2 == "T" {print $3}' | sort > "$tmp/have"

build() {       # tool, libraries
    eval cc $flags -c "$src/$1.c" -o "$tmp/t.o"
    # every other libhackrf function the tool calls: succeed and do nothing
    nm -u "$tmp/t.o" | awk '{print $NF}' | grep '^hackrf_' | sort -u > "$tmp/need"
    comm -23 "$tmp/need" "$tmp/have" | sed 's/.*/int &(void) { return 0; }/' > "$tmp/rest.c"
    cc -std=gnu11 -w -c "$tmp/rest.c" -o "$tmp/r.o"
    cc "$tmp/t.o" "$tmp/f.o" "$tmp/r.o" -o "$out/$1" $2 -lpthread -lm
    echo "built $out/$1 from $src"
}

src="$1/host/hackrf-tools/src"
build hackrf_transfer ""
for t in biast clock spiflash; do
    if [ -f "$src/hackrf_$t.c" ]; then build "hackrf_$t" ""; fi
done
if echo '#include <fftw3.h>' | eval cc $flags -E - > /dev/null 2>&1; then
    build hackrf_sweep "${LDFLAGS:-} -lfftw3f"
else
    echo "no fftw3.h: hackrf_sweep not built"
fi
rm -rf "$tmp"
