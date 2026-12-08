#!/bin/bash
# Build Mozilla's vendored standalone zucchini (Linux) with plain clang++. Usage: build.sh FIREFOX_SRC OUTDIR
set -euo pipefail
SRC=$1; OUT=$2; EXTRA=${EXTRA:-}; mkdir -p "$OUT/obj"
Z=$SRC/third_party/zucchini
srcs() { python3 -I - "$1" <<'PY'
import re,sys
t=open(sys.argv[1]).read()
keep=[]
for blk in re.split(r'\nif ', t):
    head=blk.split('\n',1)[0]
    if blk is not None and (not head.startswith('CONFIG') or 'Linux' in head):
        keep+=re.findall(r'"(/third_party/zucchini/[^"]+\.cc)"', blk)
print("\n".join(keep))
PY
}
mkdir -p "$OUT/inc/mozilla"; cp "$Z/moz_zucchini.h" "$OUT/inc/mozilla/"
FILES=$( { srcs "$Z/moz.build"; srcs "$Z/executable/moz.build"; } | sort -u)
FLAGS="$EXTRA -std=c++20 -O2 -fexceptions -frtti -DNDEBUG -D_FILE_OFFSET_BITS=64 -DUNICODE -DENABLED_VLOG_LEVEL=1 -w
 -I$SRC/third_party/abseil-cpp -I$Z/chromium-shim -I$Z/chromium -I$Z -I$OUT/inc -I$SRC/third_party/googletest/googletest/include"
n=0
for f in $FILES; do
  o="$OUT/obj/$(echo "$f" | tr / _).o"
  [ -f "$o" ] || clang++ $FLAGS -c "$SRC$f" -o "$o" &
  n=$((n+1)); if (( n % 2 == 0 )); then wait; fi
done; wait
clang++ "$OUT"/obj/*.o -o "$OUT/zucchini" -lpthread
echo "built $OUT/zucchini from $(echo "$FILES" | wc -l) sources"
