"""Make an .apkpatch (tar) that rebuilds TARGET.apk byte-exactly from the contents of an installed seed.

usage: python3 -I mkpatch.py SEED TARGET OUT --app NAME --url URL --tag TAG --seed-vc N --target-vc N --cert SHA256
SEED is an APK (the exact installed file) or an AAB (an app installed from Google Play, whose splits Play
generated from that bundle). Needs stock zlib and the zstd CLI ($ZSTD, default `zstd`).
APKPATCH_ALLOW_ANY_ZLIB=1 skips the stock-zlib check (tests only: patch and applier then share one zlib).
"""
import argparse, hashlib, io, json, lzma, os, re, subprocess, sys, tarfile, tempfile, zipfile, zlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apkrecipe

FORMAT = 1
BIG = 1 << 20
ZSTD = os.environ.get("ZSTD", "zstd")
AGE = os.environ.get("AGE", "age")
# An X25519 key, or a post-quantum one (ML-KEM-768 + X25519; `age-keygen -pq`, age 1.3 or newer on both sides).
RECIPIENT = re.compile(r"age1[0-9a-z]{58}|age1pq1[0-9a-z]{1952}")
STOCK = {6: "36e877680443b66abe04687d59fd5eec6d21bce102be8881b69c492eac70d647",
         9: "fc69ac4e4449781fde0f8d6e413c5313c268547f644b99b6625a2b7173040e5d"}


def sha(b):
    return hashlib.sha256(b).hexdigest()


def selftest_vector():
    """~200 KB pseudo-random text with repeats and a tail match; stock zlib and zlib-ng differ on it."""
    out, x = bytearray(), 12345
    words = [b"alpha", b"beta", b"gamma", b"delta", b"mtv.com", b"lib", b"so", b"dex", b"zlib"]
    while len(out) < 200_000:
        x = (x * 1103515245 + 12345) & 0x7fffffff
        out += words[x % len(words)] + bytes([32 + (x >> 8) % 90])
    return bytes(out) + b"mtv.com"


def zlib_selftest():
    v = selftest_vector()
    got = {lvl: sha(apkrecipe.deflate(v, lvl)) for lvl in (6, 9)}
    stock = got == STOCK
    print(f"zlib {zlib.ZLIB_RUNTIME_VERSION}: {'stock' if stock else 'NOT stock'}", flush=True)
    if not stock and os.environ.get("APKPATCH_ALLOW_ANY_ZLIB") != "1":
        raise SystemExit("this Python's zlib is not stock zlib (zlib-ng?); patches would not apply on the tablet")
    return {"input_sha256": sha(v), "input_len": len(v), "L6": got[6], "L9": got[9]}


def seed_entries(path):
    """name -> raw content, as the installed app holds it."""
    z, out = zipfile.ZipFile(path), {}
    names = z.namelist()
    if "base/manifest/AndroidManifest.xml" in names:          # an app bundle
        for i in z.infolist():
            n = i.filename
            if not n.startswith("base/") or n.endswith("/"):
                continue
            top, _, sub = n[5:].partition("/")
            if top in ("lib", "assets"):
                out[n[5:]] = z.read(i)
            elif top in ("dex", "root"):
                out[sub] = z.read(i)
            # res/, manifest/, *.pb are protobuf; Play converts them on install, so they are not seeds
    else:
        for i in z.infolist():
            if not i.filename.endswith("/"):
                out[i.filename] = z.read(i)
    return out


def zstd(args, label):
    print(f"  zstd {label}", flush=True)
    subprocess.run([ZSTD, "-q", "-f", *args], check=True)


def make(seed_path, target_path, out, app, url, tag, seed_vc, target_vc, cert, package, level="--ultra -22"):
    selftest = zlib_selftest()
    tgt = open(target_path, "rb").read()
    segs, meta, lits, raws = apkrecipe.recipe(tgt)
    if lits:
        raise SystemExit(f"{len(lits)} target entries cannot be reproduced with stock zlib")
    ents, _ = apkrecipe.parse(tgt)
    doff = {e["name"]: e["doff"] for e in ents}
    seed = seed_entries(seed_path)
    print(f"seed entries: {len(seed)}", flush=True)

    work = tempfile.mkdtemp(prefix="mkpatch-", dir=os.path.dirname(os.path.abspath(out)))
    plan, parts, files = [], [], []
    old_small, new_small, new_blob = bytearray(), bytearray(), bytearray()
    stats = {}
    for s in segs:
        if s[0] == "meta":
            plan.append({"k": "meta", "len": s[1]})
            continue
        _, name, method, lvl, csize = s
        raw = raws[name]
        e = {"k": "entry", "name": name, "method": method, "level": lvl, "csize": csize, "doff": doff[name],
             "size": len(raw), "sha256": sha(raw), "ccrc": zlib.crc32(tgt[doff[name]:doff[name] + csize])}
        sd = seed.get(name)
        if sd is not None:
            e.update(seed_size=len(sd), seed_sha256=sha(sd))
        if sd is not None and sd == raw:
            e["src"] = "same"
        elif sd is not None and len(raw) >= BIG:
            part = f"big-{len(parts):03d}.zst"
            o, n = os.path.join(work, "old"), os.path.join(work, "new")
            open(o, "wb").write(sd)
            open(n, "wb").write(raw)
            zstd([*level.split(), "--long=28", f"--patch-from={o}", n, "-o", os.path.join(work, part)],
                 f"{name} ({len(raw):,} B)")
            os.remove(o)
            os.remove(n)
            parts.append(part)
            e.update(src="big", part=part)
        elif sd is not None:
            e.update(src="small", old_off=len(old_small), new_off=len(new_small))
            old_small += sd
            new_small += raw
        else:
            e.update(src="new", new_off=len(new_blob))
            new_blob += raw
        stats[e["src"]] = stats.get(e["src"], 0) + len(raw)
        plan.append(e)
    print("content bytes by source:", {k: f"{v:,}" for k, v in stats.items()}, flush=True)

    if new_small:
        o, n = os.path.join(work, "small.old"), os.path.join(work, "small.new")
        open(o, "wb").write(old_small)
        open(n, "wb").write(new_small)
        zstd([*level.split(), "--long=28", f"--patch-from={o}", n, "-o", os.path.join(work, "small.zst")], "small entries")
        os.remove(o)
        os.remove(n)
        files.append("small.zst")
    if new_blob:
        n = os.path.join(work, "new.bin")
        open(n, "wb").write(new_blob)
        zstd(["-19", "--long=27", n, "-o", os.path.join(work, "new.zst")], "new entries")
        os.remove(n)
        files.append("new.zst")
    m = os.path.join(work, "meta.bin")
    open(m, "wb").write(meta)
    zstd(["-19", m, "-o", os.path.join(work, "meta.zst")], "metadata")
    os.remove(m)

    man = {"format": FORMAT, "app": app, "package": package,
           "seed": {"versionCode": seed_vc, "source": os.path.basename(seed_path)},
           "target": {"versionCode": target_vc, "tag": tag, "url": url, "name": os.path.basename(url),
                      "size": len(tgt), "sha256": sha(tgt), "cert_sha256": cert},
           "sizes": {"small_old": len(old_small), "small_new": len(new_small), "new": len(new_blob), "meta": len(meta)},
           "zlib_selftest": selftest, "plan": plan}
    with tarfile.open(out, "w", format=tarfile.PAX_FORMAT) as t:
        mj = lzma.compress(json.dumps(man, separators=(",", ":")).encode(), preset=9)
        ti = tarfile.TarInfo("manifest.json.xz")
        ti.size, ti.mtime = len(mj), 0
        t.addfile(ti, io.BytesIO(mj))
        for f in ["meta.zst", *files, *parts]:
            t.add(os.path.join(work, f), arcname=f)
            os.remove(os.path.join(work, f))
    os.rmdir(work)
    print(f"wrote {out}: {os.path.getsize(out):,} B (target {len(tgt):,} B)", flush=True)
    return man


def encrypt(path, recipient):
    """Encrypt PATH to an age recipient (age1...) as PATH.age and remove PATH. Patches of third-party apps are
    published in a public repo, so only the holder of the matching identity can read them."""
    if not RECIPIENT.fullmatch(recipient or ""):
        raise SystemExit("no valid age recipient (age1...): refusing to publish an unencrypted patch")
    out = path + ".age"
    subprocess.run([AGE, "-r", recipient, "-o", out, path], check=True)
    os.remove(path)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("seed"); ap.add_argument("target"); ap.add_argument("out")
    ap.add_argument("--app", required=True); ap.add_argument("--package", required=True)
    ap.add_argument("--url", required=True); ap.add_argument("--tag", required=True)
    ap.add_argument("--seed-vc", type=int, required=True); ap.add_argument("--target-vc", type=int, required=True)
    ap.add_argument("--cert", required=True); ap.add_argument("--level", default="--ultra -22")
    a = ap.parse_args()
    make(a.seed, a.target, a.out, a.app, a.url, a.tag, a.seed_vc, a.target_vc, a.cert, a.package, a.level)


if __name__ == "__main__":
    main()
