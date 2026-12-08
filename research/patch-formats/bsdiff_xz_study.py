"""Size study: per big entry, zstd patch-from (as shipped) vs bsdiff raw streams + xz/bz2; xz on shipped parts."""
import bz2, json, lzma, os, subprocess, sys, time, zipfile
import bsdiff4.core as bc

seed, target, pdir = sys.argv[1:4]
only = sys.argv[4:]  # optional entry names
man = json.loads(lzma.decompress(open(os.path.join(pdir, "manifest.json.xz"), "rb").read()))
zs, zt = zipfile.ZipFile(seed), zipfile.ZipFile(target)
xz = lambda b: len(lzma.compress(b, preset=9 | lzma.PRESET_EXTREME))
M = 1 << 20
rows = []
# 1) xz -9e over each shipped part (already zstd)
tot_zst = tot_xz = 0
for f in sorted(os.listdir(pdir)):
    if f.endswith(".zst"):
        b = open(os.path.join(pdir, f), "rb").read()
        tot_zst += len(b); tot_xz += xz(b)
print(f"shipped zstd parts {tot_zst/M:.2f} MiB; each re-xz'd {tot_xz/M:.2f} MiB")
# 2) per big entry: bsdiff streams
for e in man["plan"]:
    if e.get("src") != "big" or (only and e["name"] not in only):
        continue
    part = os.path.getsize(os.path.join(pdir, e["part"]))
    if part < 50_000:
        continue
    o, n = zs.read(e["name"]), zt.read(e["name"])
    t = time.time(); ctrl, diff, extra = bc.diff(o, n); dt = time.time() - t
    cb = ctrl if isinstance(ctrl, bytes) else b"".join(x.to_bytes(8, "little", signed=True) for c in ctrl for x in c)
    sx = (xz(cb), xz(diff), xz(extra)); sb = sum(len(bz2.compress(x, 9)) for x in (cb, diff, extra))
    print(f"{e['name']}: {len(n)/M:.1f} MiB | zstd patch {part/M:.3f} | bsdiff bz2 {sb/M:.3f} | "
          f"bsdiff xz {sum(sx)/M:.3f} (ctrl {sx[0]/M:.2f} diff {sx[1]/M:.2f} extra {sx[2]/M:.2f}) | diff {dt:.0f}s", flush=True)
