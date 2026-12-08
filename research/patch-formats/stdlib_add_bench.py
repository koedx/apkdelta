"""Stdlib-only bytewise add mod 256 (the bspatch inner step) via big-int SWAR, vs numpy if present."""
import os, time
N, C = 117 << 20, 1 << 20
a, b = os.urandom(C), os.urandom(C)
L, H = int.from_bytes(b"\x7f" * C, "little"), int.from_bytes(b"\x80" * C, "little")
def add(x, y):
    xi, yi = int.from_bytes(x, "little"), int.from_bytes(y, "little")
    return (((xi & L) + (yi & L)) ^ ((xi ^ yi) & H)).to_bytes(len(x), "little")
r = add(a, b); assert r == bytes((p + q) & 255 for p, q in zip(a[:4096], b[:4096])) + r[4096:] and all(r[i] == (a[i] + b[i]) & 255 for i in range(0, C, 9973))
t = time.time()
for _ in range(N // C): add(a, b)
print(f"stdlib SWAR: {N >> 20} MiB in {time.time() - t:.2f} s")
