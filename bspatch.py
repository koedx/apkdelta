"""bspatch - patch format 2 of apd (koedx/apkdelta): one bsdiff over a whole APK, xz-compressed streams.

Shared by the maker (patchgen/release_patches.py) and the applier (apd.py), so the format has one home.
Standard library only. Applying needs the old file on disk, not in memory: about 50 MB of RAM for any size.

A patch is an uncompressed tar: manifest.json.xz, ctrl.xz, diff.xz, extra.xz. The streams are bsdiff 4's:
ctrl holds triples of sign-magnitude 64-bit integers (add, copy, seek); each step adds `add` bytes of diff
to the old file, copies `copy` bytes of extra, then moves `seek` in the old file.
"""
import bz2, hashlib, io, json, lzma, os, re, struct, tarfile

FORMAT, MODE = 2, "file"
SUFFIX = ".apkpatch"
HEX = 16                    # digits of the source SHA-256 in an asset name; the manifest has all 64
BLOCK = 1 << 20
DICT = 4 << 20              # xz dictionary: the applier's memory per stream; larger saved nothing (docs/status.md)
STREAMS = ("ctrl", "diff", "extra")
MAX_MANIFEST = 1 << 20
SHA = re.compile(r"[0-9a-f]{64}")


class PatchError(Exception):
    """The patch is damaged, or it does not fit the given file."""


def patch_name(asset, source_sha):
    """Filen-armv7.apk + 6398... -> Filen-armv7.from-6398cfdf9f12c260.apkpatch"""
    return f"{asset.removesuffix('.apk')}.from-{source_sha[:HEX]}{SUFFIX}"


# ---------------------------------------------------------------- make

def read_bsdiff40(raw):
    """(ctrl, diff, extra, new size) of a patch written by bsdiff 4 (bzip2 streams)."""
    if raw[:8] != b"BSDIFF40":
        raise PatchError("not a BSDIFF40 file")
    nc, nd, new = struct.unpack("<qqq", raw[8:32])
    return (bz2.decompress(raw[32:32 + nc]), bz2.decompress(raw[32 + nc:32 + nc + nd]),
            bz2.decompress(raw[32 + nc + nd:]), new)


def write(out, ctrl, diff, extra, source, target):
    """Write a patch. source and target are dicts with sha256 and size (extra keys are kept)."""
    lzma2 = [{"id": lzma.FILTER_LZMA2, "preset": 9 | lzma.PRESET_EXTREME, "dict_size": DICT}]
    man = {"format": FORMAT, "mode": MODE, "source": source, "target": target}
    members = [("manifest.json.xz", lzma.compress(json.dumps(man, separators=(",", ":")).encode()))]
    members += [(f"{n}.xz", lzma.compress(b, check=lzma.CHECK_CRC32, filters=lzma2))
                for n, b in zip(STREAMS, (ctrl, diff, extra))]
    with tarfile.open(out, "w", format=tarfile.USTAR_FORMAT) as t:
        for name, data in members:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))


# ---------------------------------------------------------------- apply

class _Stream:
    """Exact-length reads from an xz member, never holding more than about a block of output."""

    def __init__(self, tar, name):
        self.name = name
        try:
            self.src = tar.extractfile(f"{name}.xz")
        except KeyError:
            raise PatchError(f"the patch has no {name} stream")
        self.xz = lzma.LZMADecompressor(lzma.FORMAT_XZ, memlimit=64 << 20)
        self.buf = bytearray()

    def read(self, n):
        while len(self.buf) < n:
            if self.xz.eof:
                raise PatchError(f"the {self.name} stream is too short")
            chunk = self.src.read(65536) if self.xz.needs_input else b""
            if self.xz.needs_input and not chunk:
                raise PatchError(f"the {self.name} stream is cut off")
            self.buf += self.xz.decompress(chunk, max_length=BLOCK)
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out


def _add(x, y, masks={}):
    """Bytewise x + y (mod 256) of equal-length bytes with big integers: no numpy on the tablet."""
    n = len(x)
    if n != masks.get("n"):
        masks.update(n=n, low=int.from_bytes(b"\x7f" * n, "little"), high=int.from_bytes(b"\x80" * n, "little"))
    low, high = masks["low"], masks["high"]
    a, b = int.from_bytes(x, "little"), int.from_bytes(y, "little")
    return (((a & low) + (b & low)) ^ ((a ^ b) & high)).to_bytes(n, "little")


def _signed(v):
    return -(v & 0x7FFFFFFFFFFFFFFF) if v >> 63 else v


def read_manifest(path):
    """The checked manifest of a format 2 patch."""
    try:
        with tarfile.open(path, "r:") as t:
            raw = lzma.LZMADecompressor().decompress(t.extractfile("manifest.json.xz").read(MAX_MANIFEST),
                                                     max_length=MAX_MANIFEST)
        man = json.loads(raw)
        if man.get("format") != FORMAT or man.get("mode") != MODE:
            raise PatchError(f"unsupported patch format {man.get('format')} {man.get('mode', '')}".rstrip())
        for side in ("source", "target"):
            if not SHA.fullmatch(man[side]["sha256"]) or not isinstance(man[side]["size"], int) \
                    or man[side]["size"] < 0:
                raise PatchError(f"bad {side} in the patch manifest")
        return man
    except (tarfile.TarError, lzma.LZMAError, KeyError, TypeError, AttributeError, ValueError) as e:
        raise PatchError(f"unreadable patch: {type(e).__name__}: {e}")


def apply(patch, old, new, progress=lambda n: None):
    """Rebuild the target from the file `old` into `new`; returns the manifest. Raises PatchError unless
    `new` has the size and SHA-256 the manifest promises. The caller removes `new` after an error."""
    man = read_manifest(patch)
    size, src_size = man["target"]["size"], man["source"]["size"]
    digest = hashlib.sha256()
    fd = os.open(old, os.O_RDONLY)
    try:
        if os.fstat(fd).st_size != src_size:
            raise PatchError(f"the source file has {os.fstat(fd).st_size} bytes, the patch expects {src_size}")
        with tarfile.open(patch, "r:") as t, open(new, "wb") as out:
            ctrl, diff, extra = (_Stream(t, n) for n in STREAMS)
            done = pos = 0
            olds, steps = bytearray(), []       # old bytes awaiting diff, and [(added, copied)] in output order

            def flush():
                """diff is one contiguous stream, so many small steps are added in one big operation."""
                if olds:
                    added = memoryview(_add(bytes(olds), diff.read(len(olds))))
                parts, p = [], 0
                for a, c in steps:
                    if a:
                        parts.append(added[p:p + a])
                        p += a
                    if c:
                        parts.append(extra.read(c))
                data = b"".join(parts)
                out.write(data)
                digest.update(data)
                progress(len(data))
                olds.clear()
                steps.clear()

            while done < size:
                add, copy, seek = (_signed(v) for v in struct.unpack("<QQQ", ctrl.read(24)))
                if add < 0 or copy < 0 or add + copy > size - done or (not add and not copy and not seek):
                    raise PatchError("bad control data")
                if add and not 0 <= pos <= src_size - add:
                    raise PatchError("control data points outside the source file")
                done += add + copy
                while add:
                    n = min(add, BLOCK - len(olds))
                    b = os.pread(fd, n, pos)
                    if len(b) != n:
                        raise PatchError("short read from the source file")
                    olds += b
                    steps.append((n, 0))
                    pos, add = pos + n, add - n
                    if len(olds) == BLOCK:
                        flush()
                while copy:
                    n = min(copy, BLOCK)
                    steps.append((0, n))
                    copy -= n
                    if n == BLOCK:
                        flush()
                if len(steps) >= 8192:
                    flush()
                pos += seek
            flush()
    except (tarfile.TarError, lzma.LZMAError) as e:
        raise PatchError(f"damaged patch: {type(e).__name__}: {e}")
    finally:
        os.close(fd)
    if digest.hexdigest() != man["target"]["sha256"]:
        raise PatchError("the rebuilt file does not match the target SHA-256")
    return man
