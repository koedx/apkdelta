"""Writes tests/samples/: small release patches (format 2) with what must come of each.

Two programs apply release patches: apd (bspatch.py) and SoftFog Core's updater (koedx/softfog,
ApkPatch.kt). Both run these samples in their tests, so they can't drift apart unnoticed; softfog's
CI compares its copy with this folder. Run it only when the format changes, and copy the result
to softfog's core/src/test/resources/apkpatch/.
"""
import hashlib, io, json, lzma, os, struct, sys, tarfile

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(here))
import bspatch  # noqa: E402

out = os.path.join(here, "samples")


def noise(seed, n):
    """n repeatable bytes that don't compress."""
    b = b"".join(hashlib.sha256(f"{seed}:{i}".encode()).digest() for i in range(n // 32 + 1))
    return b[:n]


def side(b):
    return {"sha256": hashlib.sha256(b).hexdigest(), "size": len(b)}


def num(v):
    return struct.pack("<Q", v if v >= 0 else -v | 1 << 63)


def patch(old, steps):
    """(ctrl, diff, extra, new) from steps of (add, change, extra bytes, seek); change: every 97th byte differs."""
    ctrl, diff, extra, new, pos = b"", b"", b"", b"", 0
    for add, change, more, seek in steps:
        d = bytes((i * 7 % 256) if change and i % 97 == 0 else 0 for i in range(add))
        new += bytes((x + y) & 255 for x, y in zip(old[pos:pos + add], d)) + more
        ctrl += num(add) + num(len(more)) + num(seek)
        diff += d
        extra += more
        pos += add + seek
    return ctrl, diff, extra, new


def main():
    os.makedirs(out, exist_ok=True)
    old = noise("old", 150_000)
    want = []

    def sample(name, note, ok, make):
        path = os.path.join(out, name)
        new = make(path)
        want.append({"patch": name, "note": note, "ok": ok, **({"target": side(new)} if ok else {})})

    good = patch(old, [
        (100_000, True, b"", -100_000),          # longer than either applier's buffer, then back to the start
        (10, False, noise("more", 777), 120_000),
        (0, False, b"", -50_000),                # moves only
        (30_000, True, bytes(1_300_000), 0),     # more new bytes than one block
        (1, True, b"x", 0),
    ])

    def write(streams=good, source=None, target=None):
        def make(path):
            bspatch.write(path, *streams[:3], source or side(old), target or side(streams[3]))
            return streams[3]
        return make

    def format3(path):
        write()(path)
        with tarfile.open(path) as t:
            parts = [(m.name, t.extractfile(m).read()) for m in t]
        man = json.loads(lzma.decompress(parts[0][1]))
        man["format"] = 3
        parts[0] = (parts[0][0], lzma.compress(json.dumps(man).encode()))
        with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT) as t:
            for name, data in parts:
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                t.addfile(ti, io.BytesIO(data))

    def cut(path):
        write()(path)
        with open(path, "r+b") as f:
            f.truncate(4096)

    c, d, e, new = good
    sample("good.apkpatch", "long and empty steps, moves in both directions", True, write())
    sample("whole.apkpatch", "nothing in common with the old file", True, write((num(0) + num(5000) + num(0), b"", noise("new", 5000), noise("new", 5000))))
    sample("other-source.apkpatch", "made for a file of another size", False, write(source={**side(old), "size": len(old) + 1}))
    sample("outside.apkpatch", "adds to bytes past the end of the old file", False, write((num(0) + num(1) + num(149_999) + num(2) + num(0) + num(0), b"\0\0", b"x", b"x??")))
    sample("negative.apkpatch", "a negative length", False, write((num(-5) + num(5) + num(0) + c, d, e, new)))
    sample("short-diff.apkpatch", "the diff stream ends early", False, write((c, d[:-1], e, new)))
    sample("too-much.apkpatch", "steps for more bytes than the target has", False, write(target={**side(new), "size": len(new) - 1}))
    sample("format-3.apkpatch", "a format from the future", False, format3)
    sample("cut-off.apkpatch", "a download that broke off", False, cut)
    with open(os.path.join(out, "old.bin"), "wb") as f:
        f.write(old)
    with open(os.path.join(out, "samples.json"), "w") as f:
        json.dump(want, f, indent=1)
        f.write("\n")
    print("\n".join(f"{os.path.getsize(os.path.join(out, w['patch'])):7} {w['patch']}" for w in want))


if __name__ == "__main__":
    main()
