"""Build a zucchini -impose string pairing stored .dex/.so entries of two APKs by name."""
import struct, sys, zipfile
def spans(p):
    z, f, out = zipfile.ZipFile(p), open(p, "rb"), {}
    for i in z.infolist():
        if i.compress_type == 0 and i.filename.endswith((".dex", ".so")) and i.file_size > 0:
            f.seek(i.header_offset); h = f.read(30)
            n, e = struct.unpack_from("<HH", h, 26)
            out[i.filename] = (i.header_offset + 30 + n + e, i.file_size)
    return out
a, b = spans(sys.argv[1]), spans(sys.argv[2])
kinds = set(sys.argv[3].split(",")) if len(sys.argv) > 3 else {".dex", ".so"}
pairs = [f"{a[k][0]}+{a[k][1]}={b[k][0]}+{b[k][1]}" for k in sorted(a.keys() & b.keys()) if k.endswith(tuple(kinds))]
print(",".join(pairs))
