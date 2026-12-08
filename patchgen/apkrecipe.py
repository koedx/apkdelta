"""APK recipe: split an APK into (metadata bytes, per-entry raw content + deflate level) and rebuild it.

recipe(apk) -> dict with 'segments' covering the file in order:
  ("meta", length)                         bytes taken in order from the meta blob
  ("entry", name, method, level, csize)    entry data: raw content of `name`, deflated at `level` (method 8)
                                           or stored (method 0); level None = not reproducible (literal)
"""
import hashlib, struct, sys, zlib

LEVELS = (6, 9, 1, 2, 3, 4, 5, 7, 8)


def deflate(raw, level):
    c = zlib.compressobj(level, zlib.DEFLATED, -15, 8, zlib.Z_DEFAULT_STRATEGY)
    return c.compress(raw) + c.flush()


def parse(buf):
    eocd = buf.rfind(b"PK\x05\x06", max(0, len(buf) - 65557))
    (_, _, _, _, n, cd_size, cd_off, _) = struct.unpack("<IHHHHIIH", buf[eocd:eocd + 22])
    if n == 0xFFFF or cd_off == 0xFFFFFFFF:
        raise SystemExit("zip64 not supported")
    ents, p = [], cd_off
    for _ in range(n):
        (sig, _, _, flags, method, _, _, crc, csize, usize, nl, el, cl, _, _, _, loff) = \
            struct.unpack("<IHHHHHHIIIHHHHHII", buf[p:p + 46])
        assert sig == 0x02014B50
        name = buf[p + 46:p + 46 + nl].decode("utf-8")
        ents.append(dict(name=name, flags=flags, method=method, crc=crc, csize=csize, usize=usize, loff=loff))
        p += 46 + nl + el + cl
    for e in ents:
        h = buf[e["loff"]:e["loff"] + 30]
        assert h[:4] == b"PK\x03\x04", e["name"]
        nl, el = struct.unpack("<HH", h[26:30])
        e["doff"] = e["loff"] + 30 + nl + el
    return ents, cd_off


def recipe(buf, log=print):
    """Return (segments, meta_bytes, literals{name: compressed bytes}, raws{name: raw})."""
    ents, cd_off = parse(buf)
    ents.sort(key=lambda e: e["doff"])
    segs, meta, lits, raws, pos = [], bytearray(), {}, {}, 0
    stat = {"reproduced": 0, "literal": 0, "stored": 0}
    for e in ents:
        if e["doff"] > pos:
            segs.append(("meta", e["doff"] - pos)); meta += buf[pos:e["doff"]]
        data = buf[e["doff"]:e["doff"] + e["csize"]]
        if e["method"] == 0:
            raws[e["name"]] = data; segs.append(("entry", e["name"], 0, None, e["csize"])); stat["stored"] += e["csize"]
        elif e["method"] == 8:
            raw = zlib.decompress(data, -15); raws[e["name"]] = raw
            lvl = next((l for l in LEVELS if deflate(raw, l) == data), None)
            if lvl is None:
                lits[e["name"]] = data; stat["literal"] += e["csize"]
            else:
                stat["reproduced"] += e["csize"]
            segs.append(("entry", e["name"], 8, lvl, e["csize"]))
        else:
            raise SystemExit(f"unsupported method {e['method']} for {e['name']}")
        pos = e["doff"] + e["csize"]
    segs.append(("meta", len(buf) - pos)); meta += buf[pos:]
    log(f"entries {len(ents)}  deflate reproduced {stat['reproduced']:,} B  literal {stat['literal']:,} B  "
        f"stored {stat['stored']:,} B  meta {len(meta):,} B")
    return segs, bytes(meta), lits, raws


def rebuild(segs, meta, lits, raw_of):
    out, mp = bytearray(), 0
    for s in segs:
        if s[0] == "meta":
            out += meta[mp:mp + s[1]]; mp += s[1]
        else:
            _, name, method, lvl, csize = s
            if method == 0:
                out += raw_of(name)
            elif lvl is None:
                out += lits[name]
            else:
                out += deflate(raw_of(name), lvl)
    return bytes(out)


if __name__ == "__main__":
    buf = open(sys.argv[1], "rb").read()
    segs, meta, lits, raws = recipe(buf)
    from collections import Counter
    print("levels:", Counter(s[3] for s in segs if s[0] == "entry" and s[2] == 8))
    if lits:
        print("literal entries:", sorted(lits, key=lambda n: -len(lits[n]))[:10])
    new = rebuild(segs, meta, lits, raws.__getitem__)
    print("rebuilt", len(new), "sha256", hashlib.sha256(new).hexdigest())
    print("target ", len(buf), "sha256", hashlib.sha256(buf).hexdigest())
    print("PARITY" if new == buf else "MISMATCH")
