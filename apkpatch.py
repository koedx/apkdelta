"""apkpatch: rebuild an APK byte-exactly from an installed older version plus an .apkpatch file, then install it.

The patch carries the target's ZIP metadata, per-entry deflate levels and zstd deltas of changed entries
against the installed (seed) app's contents. Seed entries are read from the installed split APKs over adb.
Any seed entry that does not match is fetched from the target URL by HTTP Range instead.
Result is checked against the target's SHA-256 before install; Android verifies the signature.

usage: apkpatch.py [PATCH] [--repo OWNER/NAME] [--app NAME] [--set-anchor URL] [--no-install] [--serial S]
                   [--seed-apk FILE ...] [--dir DIR] [--identity FILE]
Published patches are age-encrypted (PATCH.apkpatch.age): after the release digest check they are decrypted
next to the download with the identity in ~/.config/apkdelta/age-key.txt (--identity, $APKPATCH_AGE_KEY).
With --repo: keep the repo's patch workflow enabled, download the staged patch for the installed build
(resumable), apply it, and after an asserted install move the anchor (repo variable <APP>_ANCHOR) and
run the workflow. See docs/design.md "Patches".
Needs: python3 (stock zlib), zstd and age (pkg install zstd age), adb, gh (for --repo), apkdelta.py alongside.
Exit codes: 0 ok (also a declined prompt), 1 install failed, 2 preflight/usage, 3 network, 4 verification, 130 interrupted.
"""
import argparse, hashlib, json, lzma, os, re, shutil, subprocess, sys, tarfile, time, types, urllib.request, zlib

APP_VERSION = "0.4.0"
REVISION_DATE = "2026-12-08"
CHUNK = 1 << 20
MARGIN = 64 * 1024 * 1024

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apkdelta as ad
log, warn, banner, confirm, mb, Fail, SeedFail = ad.log, ad.warn, ad.banner, ad.confirm, ad.mb, ad.Fail, ad.SeedFail


# ---------------------------------------------------------------- seed sources

class LocalSeed(ad.LocalFile):
    def stream(self, start, end, sink):
        with open(self.path, "rb") as f:
            f.seek(start)
            left = end - start
            while left:
                b = f.read(min(CHUNK, left))
                if not b:
                    raise SeedFail(f"{self.path}: short read")
                sink(b)
                left -= len(b)


class SeedIndex:
    """name -> (source, data offset, method, csize) across all split APKs of the installed app."""
    def __init__(self, sources):
        self.map = {}
        for src in sources:
            ents, _, _ = ad.parse_zip(src, src.size)
            for name, e in ents.items():
                self.map.setdefault(name.decode("utf-8"), (src, e))
            log(f"  {getattr(src, 'path', '?')}: {len(ents)} entries")
        self.sources = sources

    def stream_raw(self, name, sink):
        """Feed the entry's uncompressed content to sink; return (sha256, size) or None if absent."""
        hit = self.map.get(name)
        if not hit:
            return None
        src, e = hit
        h = src.read(e["off"], 30)
        start = e["off"] + 30 + int.from_bytes(h[26:28], "little") + int.from_bytes(h[28:30], "little")
        hs, n = hashlib.sha256(), [0]

        def out(b):
            hs.update(b); n[0] += len(b); sink(b)
        if e["method"] == 0:
            src.stream(start, start + e["csize"], out)
        elif e["method"] == 8:
            d = zlib.decompressobj(-15)
            src.stream(start, start + e["csize"], lambda b: out(d.decompress(b)))
            out(d.flush())
        else:
            raise SeedFail(f"seed entry {name}: unsupported method {e['method']}")
        return hs.hexdigest(), n[0]


# ---------------------------------------------------------------- helpers

def selftest_vector():
    """~200 KB pseudo-random text with repeats and a tail match; stock zlib and zlib-ng differ on it."""
    out, x = bytearray(), 12345
    words = [b"alpha", b"beta", b"gamma", b"delta", b"mtv.com", b"lib", b"so", b"dex", b"zlib"]
    while len(out) < 200_000:
        x = (x * 1103515245 + 12345) & 0x7fffffff
        out += words[x % len(words)] + bytes([32 + (x >> 8) % 90])
    return bytes(out) + b"mtv.com"


def zlib_selftest(st):
    ver = zlib.ZLIB_RUNTIME_VERSION
    vec = selftest_vector()
    ok = hashlib.sha256(vec).hexdigest() == st["input_sha256"]
    for lvl in (6, 9):
        c = zlib.compressobj(lvl, zlib.DEFLATED, -15, 8, zlib.Z_DEFAULT_STRATEGY)
        ok = ok and hashlib.sha256(c.compress(vec) + c.flush()).hexdigest() == st[f"L{lvl}"]
    log(f"  python zlib {ver}: {'matches stock zlib' if ok else 'DIFFERS from stock zlib'}")
    if not ok:
        raise Fail(f"this Python's zlib ({ver}) does not produce stock zlib output, so the APK cannot be "
                   "rebuilt byte-exactly here", 2)


def run(cmd):
    log("  $ " + " ".join(os.path.basename(c) if os.sep in c and not c.startswith("--") else
                          (c.split("=", 1)[0] + "=" + os.path.basename(c.split("=", 1)[1]) if "=" in c and os.sep in c else c)
                          for c in cmd))
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True)
    if p.returncode != 0:
        raise Fail(f"{cmd[0]} failed (exit {p.returncode}): {p.stderr.decode(errors='replace').strip()[:300]}", 4)


def fetch_range(url, start, length, tries=5):
    for k in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{start + length - 1}",
                                                       "User-Agent": f"apkpatch/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=60) as r:
                cr = r.headers.get("Content-Range", "")
                if r.status != 206 or not cr.startswith(f"bytes {start}-{start + length - 1}/"):
                    raise Fail(f"bad range response {r.status} {cr!r}", 3)
                data = r.read()
            if len(data) == length:
                return data
            raise Fail(f"short range read {len(data)}/{length}", 3)
        except ad.NET_ERRORS as e:
            warn(f"range fetch try {k}/{tries} failed: {e}")
            time.sleep(min(2 ** k, 20))
    raise Fail(f"could not fetch bytes {start}+{length} of {url}", 3)


def extract(t, member, dest):
    with t.extractfile(member) as src, open(dest, "wb") as dst:
        shutil.copyfileobj(src, dst, CHUNK)


def free_bytes(path):
    return shutil.disk_usage(path).free


def installed_version(adb, pkg):
    out = adb.text(f"dumpsys package {pkg} | grep -m1 versionCode")
    for tok in out.split():
        if tok.startswith("versionCode="):
            return int(tok.split("=", 1)[1])
    raise SeedFail(f"could not read versionCode of {pkg}: {out!r}")


# ---------------------------------------------------------------- build

class Writer:
    def __init__(self, f, total):
        self.f, self.prog, self.crc = f, ad.Progress(total, "build"), 0

    def write(self, b):
        if b:
            self.f.write(b)
            self.crc = zlib.crc32(b, self.crc)
            self.prog.add(len(b))


def emit(w, e, feed):
    """Write entry data from raw chunks produced by feed(sink); return (sha256, raw size, written)."""
    pos, w.crc = w.f.tell(), 0
    comp = zlib.compressobj(e["level"], zlib.DEFLATED, -15, 8, zlib.Z_DEFAULT_STRATEGY) if e["method"] == 8 else None
    hs, n = hashlib.sha256(), [0]

    def sink(b):
        hs.update(b); n[0] += len(b)
        w.write(comp.compress(b) if comp else b)
    feed(sink)
    if comp:
        w.write(comp.flush())
    return hs.hexdigest(), n[0], w.f.tell() - pos, w.crc


def file_feed(path, off=0, size=None):
    def feed(sink):
        with open(path, "rb") as f:
            f.seek(off)
            left = os.path.getsize(path) - off if size is None else size
            while left:
                b = f.read(min(CHUNK, left))
                if not b:
                    raise Fail(f"{path}: short read", 4)
                sink(b); left -= len(b)
    return feed


def build(t, man, seeds, part, tmp):
    url, plan = man["target"]["url"], man["plan"]
    stats = {"same": 0, "big": 0, "small": 0, "new": 0, "fetched": 0}
    meta = os.path.join(tmp, "meta.bin")
    extract(t, "meta.zst", os.path.join(tmp, "meta.zst"))
    run(["zstd", "-q", "-f", "-d", os.path.join(tmp, "meta.zst"), "-o", meta])

    small = [e for e in plan if e.get("src") == "small"]
    small_ok = bool(small)
    if small:
        banner(f"Seed: {len(small)} small changed entries")
        old = os.path.join(tmp, "small.old")
        with open(old, "wb") as f:
            for e in small:
                got = seeds.stream_raw(e["name"], f.write)
                if got != (e["seed_sha256"], e["seed_size"]):
                    warn(f"seed mismatch for {e['name']}; small entries will be fetched from the target URL")
                    small_ok = False
                    break
        if small_ok:
            extract(t, "small.zst", os.path.join(tmp, "small.zst"))
            run(["zstd", "-q", "-f", "-d", "--long=28", f"--patch-from={old}", os.path.join(tmp, "small.zst"),
                 "-o", os.path.join(tmp, "small.new")])
        os.remove(old)
    if any(e.get("src") == "new" for e in plan):
        extract(t, "new.zst", os.path.join(tmp, "new.zst"))
        run(["zstd", "-q", "-f", "-d", "--long=27", os.path.join(tmp, "new.zst"), "-o", os.path.join(tmp, "new.bin")])

    banner("Build")
    with open(part, "wb") as f, open(meta, "rb") as mf:
        w = Writer(f, man["target"]["size"])
        for e in plan:
            if e["k"] == "meta":
                w.write(mf.read(e["len"]))
                continue
            src, pos = e["src"], f.tell()
            if src == "small" and not small_ok:
                src = "fetch"
            if src == "same":
                got = emit(w, e, lambda s, n=e["name"]: seeds.stream_raw(n, s))
            elif src == "big":
                w.prog.finish()
                log(f"  delta {e['name']} ({mb(e['size'])})")
                old, new, p = (os.path.join(tmp, x) for x in ("big.old", "big.new", "big.zst"))
                with open(old, "wb") as of:
                    sg = seeds.stream_raw(e["name"], of.write)
                if sg != (e["seed_sha256"], e["seed_size"]):
                    warn(f"seed mismatch for {e['name']}; fetching it from the target URL")
                    src, got = "fetch", None
                else:
                    extract(t, e["part"], p)
                    run(["zstd", "-q", "-f", "-d", "--long=28", f"--patch-from={old}", p, "-o", new])
                    got = emit(w, e, file_feed(new))
                for x in (old, new, p):
                    if os.path.exists(x):
                        os.remove(x)
            elif src == "small":
                got = emit(w, e, file_feed(os.path.join(tmp, "small.new"), e["new_off"], e["size"]))
            elif src == "new":
                got = emit(w, e, file_feed(os.path.join(tmp, "new.bin"), e["new_off"], e["size"]))
            if src != "fetch" and got != (e["sha256"], e["size"], e["csize"], e["ccrc"]):
                warn(f"rebuilt {e['name']} does not match ({got}); fetching it from the target URL")
                f.seek(pos); f.truncate(); src = "fetch"
            if src == "fetch":
                w.prog.finish()
                w.write(fetch_range(url, e["doff"], e["csize"]))
            stats["fetched" if src == "fetch" else src] += e["csize"]
        w.prog.finish()
    log("  bytes by source: " + ", ".join(f"{k} {mb(v)}" for k, v in stats.items() if v))
    return stats


# ---------------------------------------------------------------- patch repo

def gh(*args):
    if not shutil.which("gh"):
        raise Fail("gh not found (pkg install gh, then gh auth login)", 2)
    p = subprocess.run(["gh", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr).strip()


def keepalive(repo, app):
    """Scheduled workflows in public repos stop after 60 days without activity; enabling is a no-op otherwise."""
    rc, out = gh("workflow", "enable", f"{app}.yml", "--repo", repo)
    log(f"  workflow {app}.yml: " + ("enabled" if rc == 0 else f"could not enable ({out[:200]})"))


def find_patch(api, repo, app, vc):
    """Newest release fenix-nightly-<vc>-to-<N> with a digest-checked .apkpatch asset, or None."""
    token = None
    try:
        rels = ad.http_json(f"{api}/repos/{repo}/releases?per_page=30")
    except Fail as e:
        if " 404 " not in f" {e} ":
            raise
        token = ad.github_token()
        rels = ad.http_json(f"{api}/repos/{repo}/releases?per_page=30", token)
    best = None
    for r in rels:
        m = re.fullmatch(rf"{re.escape(app)}-(\d+)-to-(\d+)", r.get("tag_name", ""))
        if not m or int(m.group(1)) != vc or r.get("draft"):
            continue
        asset = ad.match_asset(r, "*.apkpatch.age") or ad.match_asset(r, "*.apkpatch")
        if asset and (best is None or int(m.group(2)) > best[0]):
            best = (int(m.group(2)), r["tag_name"], asset, r.get("body") or "")
    if not best:
        return None
    _, tag, asset, body = best
    rel = ad.describe(tag, asset, private=token is not None)
    full = re.search(r"^target-size: (\d+)$", body, re.M)
    rel["token"], rel["full"] = token, int(full.group(1)) if full else None
    return rel


def fetch_patch(rel, root, rates=None):
    final = os.path.join(root, rel["tag"], rel["name"])
    os.makedirs(os.path.dirname(final), exist_ok=True)
    if os.path.exists(final) and ad.verify(final, rel["size"], rel["sha"]):
        log(f"  cached: {final}")
        return final
    part = ad.Partial(final, rel)
    if part.note:
        warn(part.note)
    if part.have == 0:
        part.restart()
    banner("Download patch")
    remote = ad.Remote(rel["url"], rel["token"])
    try:
        ad.download(part, remote, rel["size"])
    finally:
        if rates:
            rates.learn(remote)
    if not ad.verify(part.path, rel["size"], rel["sha"]):
        part.discard()
        raise Fail("downloaded patch does not match its release digest; removed it", 4)
    os.replace(part.path, final)
    if os.path.exists(part.meta):
        os.remove(part.meta)
    log(f"  {final}")
    return final


def decrypt(path, identity):
    """Decrypt a digest-checked PATCH.apkpatch.age to PATCH.apkpatch beside it; the .age file is kept so a
    rerun needs no download. Returns the plain path."""
    if not shutil.which("age"):
        raise Fail("age not found (pkg install age)", 2)
    if not os.path.isfile(identity):
        raise Fail(f"no age identity at {identity}: create it with age-keygen -o {identity} and set the "
                   f"repo variable PATCH_AGE_RECIPIENT to its public key (--identity or $APKPATCH_AGE_KEY "
                   f"point elsewhere)", 2)
    out = path[:-len(".age")]
    need = os.path.getsize(path) + MARGIN
    if free_bytes(os.path.dirname(out)) < need:
        raise Fail(f"not enough free space to decrypt ({mb(need)} needed incl. 64 MB margin)", 2)
    banner("Decrypt")
    p = subprocess.run(["age", "-d", "-i", identity, "-o", out + ".part", path],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if p.returncode != 0:
        if os.path.exists(out + ".part"):
            os.remove(out + ".part")
        raise Fail(f"age could not decrypt {path} with {identity}: {p.stderr.strip()[:300]} "
                   f"(was the patch encrypted to this identity's public key?)", 2)
    os.replace(out + ".part", out)
    log(f"  {path} -> {out} ({mb(os.path.getsize(out))})")
    return out


def installed_state(adb, pkg):
    """(versionCode, [apk paths], base.apk sha256, base.apk size) of the installed app."""
    vc = installed_version(adb, pkg)
    paths = [l.strip()[8:] for l in adb.text(f"pm path {pkg}").splitlines() if l.strip().startswith("package:")]
    base = next(p for p in paths if p.endswith("/base.apk"))
    src = ad.Seed(base, adb)
    h = hashlib.sha256()
    prog = ad.Progress(src.size, "hash base.apk")
    src.stream(0, src.size, lambda b: (h.update(b), prog.add(len(b))))
    prog.finish()
    return vc, paths, h.hexdigest(), src.size


def set_anchor(adb, pkg, repo, app, url, want_sha=None, want_vc=None):
    """Assert the installed build, then store it as the anchor and run the workflow."""
    banner("Assert install and move anchor")
    vc, paths, sha, size = installed_state(adb, pkg)
    log(f"  installed versionCode {vc}, {len(paths)} APK file(s), base.apk sha256 {sha}")
    if len(paths) != 1:
        raise Fail("the installed app still has split APKs; it is not a single archive APK", 4)
    if (want_sha and sha != want_sha) or (want_vc and vc != want_vc):
        raise Fail("the installed APK is not the build this patch produced; anchor left unchanged", 4)
    var = app.upper().replace("-", "_") + "_ANCHOR"
    body = json.dumps({"versionCode": vc, "sha256": sha, "size": size, "url": url}, separators=(",", ":"))
    rc, out = gh("variable", "set", var, "--repo", repo, "--body", body)
    if rc != 0:
        raise Fail(f"could not set {var} on {repo}: {out[:300]}", 3)
    log(f"  {var} = {body}")
    rc, out = gh("workflow", "run", f"{app}.yml", "--repo", repo)
    log(f"  workflow {app}.yml: " + ("started" if rc == 0 else f"not started ({out[:200]})"))


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(prog="apkpatch", description="Rebuild and install an APK from an .apkpatch file.")
    ap.add_argument("patch", nargs="?", help="local .apkpatch file (default: the staged patch from --repo)")
    ap.add_argument("--repo", help="patch repo (OWNER/NAME): fetch the staged patch, and move the anchor after install")
    ap.add_argument("--app", default="fenix-nightly", help="patch series name (default fenix-nightly)")
    ap.add_argument("--set-anchor", metavar="URL", help="assert the installed build and anchor it to this archive URL")
    ap.add_argument("--no-install", action="store_true", help="build and verify only")
    ap.add_argument("--serial", help="adb serial (default: ANDROID_SERIAL, the loopback device, or the only one)")
    ap.add_argument("--seed-apk", action="append", default=[], help="read the seed from local split APK(s), not adb")
    ap.add_argument("--dir", default=os.environ.get("APKDELTA_APKS") or os.path.expanduser("~/dev/apkdelta/apks"))
    ap.add_argument("--identity", default=os.environ.get("APKPATCH_AGE_KEY")
                    or os.path.expanduser("~/.config/apkdelta/age-key.txt"),
                    help="age identity for encrypted patches (default: %(default)s)")
    ap.add_argument("--patches", default=os.path.expanduser("~/dev/apkdelta/patches"), help=argparse.SUPPRESS)
    ap.add_argument("--api", default=os.environ.get("APKDELTA_API") or "https://api.github.com", help=argparse.SUPPRESS)
    ap.add_argument("--version", action="version", version=f"apkpatch {APP_VERSION} ({REVISION_DATE})")
    a = ap.parse_args(argv)
    log(f"apkpatch {APP_VERSION} ({REVISION_DATE})")
    rates = ad.Rates(a.dir)
    if not a.patch and not a.repo:
        ap.error("give a PATCH file or --repo")

    if a.set_anchor:
        if not a.repo:
            ap.error("--set-anchor needs --repo")
        adb = ad.Adb(a.serial)
        if not confirm(f"Set the {a.app} anchor on {a.repo} to the installed build at {a.set_anchor}?"):
            return 0
        set_anchor(adb, "org.mozilla.fenix", a.repo, a.app, a.set_anchor)
        return 0

    banner("Preflight")
    if not shutil.which("zstd"):
        raise Fail("zstd not found (pkg install zstd)", 2)
    adb = None
    if a.repo:
        keepalive(a.repo, a.app)
    path = a.patch
    if not path:
        adb = ad.Adb(a.serial)
        vc = installed_version(adb, "org.mozilla.fenix")
        log(f"  installed versionCode: {vc}")
        rel = find_patch(a.api, a.repo, a.app, vc)
        if not rel:
            log(f"  no staged patch from versionCode {vc} on {a.repo}. Either you are on the newest build, or "
                f"the anchor is another build; after a manual update run --set-anchor URL")
            return 0
        log(f"  staged patch: {rel['tag']} ({mb(rel['size'])})")
        question = f"Download {rel['name']} ({mb(rel['size'])}, resumable) to {a.patches}?"
        if rel["full"]:
            log(f"  bandwidth : {ad.savings(rel['size'], rel['full'])}")
            r, src = rates.current()
            log(f"  link      : download {ad.rate(r['bw_Bps'])} ({src['bw_Bps']}), "
                f"rebuild {ad.rate(r['rebuild_Bps'])} ({src['rebuild_Bps']})")
            worth, reason = ad.patch_verdict(rel["size"], rel["full"], r)
            if worth:
                log(f"  verdict   : patch {reason}")
            else:
                warn(f"a full download looks cheaper: {reason}. apkpatch has no full-download path; "
                     f"declining leaves the update to a manual install of the target build")
                question = f"Download the patch anyway? {question}"
        if not confirm(question):
            return 0
        path = fetch_patch(rel, a.patches, rates)
    enc = None
    if path.endswith(".age"):
        enc, path = path, decrypt(path, a.identity)

    t = tarfile.open(path, "r:")
    man = json.loads(lzma.decompress(t.extractfile("manifest.json.xz").read()))
    if man.get("format") != 1:
        raise Fail(f"unsupported patch format {man.get('format')}", 2)
    tg, pkg, app = man["target"], man["package"], man.get("app") or a.app
    log(f"  patch : {path} ({mb(os.path.getsize(path))})")
    log(f"  seed  : {pkg} versionCode {man['seed']['versionCode']}")
    log(f"  target: versionCode {tg['versionCode']}, {tg['name']} ({mb(tg['size'])}), build {tg['tag']}")
    log(f"  bandwidth: {ad.savings(os.path.getsize(enc or path), tg['size'])} (patch vs full APK)")
    zlib_selftest(man["zlib_selftest"])

    outdir = os.path.join(a.dir, app, tg["tag"])
    os.makedirs(outdir, exist_ok=True)
    final, part, tmp = os.path.join(outdir, tg["name"]), os.path.join(outdir, tg["name"] + ".part"), \
        os.path.join(outdir, ".apkpatch-tmp")

    paths = []
    if not a.no_install or not a.seed_apk:
        adb = adb or ad.Adb(a.serial)
        vc = installed_version(adb, pkg)
        log(f"  installed versionCode: {vc}")
        if vc == tg["versionCode"]:
            log("  target version already installed")
            if a.repo and confirm(f"Assert it and move the {app} anchor on {a.repo}?"):
                set_anchor(adb, pkg, a.repo, app, tg["url"], tg["sha256"], tg["versionCode"])
            return 0
        if vc != man["seed"]["versionCode"]:
            raise Fail(f"installed versionCode {vc} is not this patch's seed ({man['seed']['versionCode']})", 2)
        paths = [l.strip()[8:] for l in adb.text(f"pm path {pkg}").splitlines() if l.strip().startswith("package:")]
        base = next(p for p in paths if p.endswith("/base.apk"))
        bs = ad.Seed(base, adb)
        be, bcd, bre = ad.parse_zip(bs, bs.size)
        certs = ad.signer_certs(bs, be, bcd, bre)
        ad.show_certs(certs)
        if tg["cert_sha256"] not in certs:
            raise Fail("the installed app is signed with a different certificate than the target, so Android "
                       "would refuse this update (it would need an uninstall, which deletes the app's data)", 2)
        log("  certificate matches the target's")
    seeds = SeedIndex([LocalSeed(p) for p in a.seed_apk] if a.seed_apk else [ad.Seed(p, adb) for p in paths])

    done = os.path.exists(final) and ad.verify(final, tg["size"], tg["sha256"])
    big = max([e["size"] + e["seed_size"] for e in man["plan"] if e.get("src") == "big"] or [0])
    s = man["sizes"]
    need = 0 if done else tg["size"] + big + s["small_old"] + s["small_new"] + s["new"] + s["meta"] + MARGIN
    banner("Plan")
    log(f"  output : {final}" + ("  (already built and verified)" if done else ""))
    log(f"  disk   : need {mb(need)} (incl. 64 MB margin), free {mb(free_bytes(outdir))}")
    if need > free_bytes(outdir):
        raise Fail("not enough free space", 2)
    steps = [] if done else ["read the installed app's files" + ("" if a.seed_apk else " over adb"),
                             "rebuild the target APK"]
    if not a.no_install:
        steps.append("install it")
        if a.repo:
            steps.append(f"assert the install and move the {app} anchor on {a.repo}")
    if not confirm(", ".join(steps).capitalize() + "?"):
        log("  declined; nothing changed")
        return 0

    if not done:
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        t0 = time.monotonic()
        try:
            stats = build(t, man, seeds, part, tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        rates.update({"rebuild_Bps": tg["size"] / max(time.monotonic() - t0, 1e-3)})
        banner("Verify")
        if not ad.verify(part, tg["size"], tg["sha256"]):
            os.remove(part)
            raise Fail("rebuilt APK does not match the target SHA-256; removed it", 4)
        os.replace(part, final)
        with open(final + ".sha256", "w") as f:
            f.write(f"{tg['sha256']} {tg['size']}\n")
        log(f"  OK sha256 {tg['sha256']}")
        log(f"  {final}")
        used = os.path.getsize(enc or path) + stats.get("fetched", 0)
        log(f"  bandwidth: {ad.savings(used, tg['size'])} (patch"
            + (f" + {mb(stats['fetched'])} fetched by range" if stats.get("fetched") else "") + ")")
    if a.no_install:
        return 0
    rc = ad.install(types.SimpleNamespace(serial=adb.serial), pkg, final)
    if rc not in (None, 0):
        return 1
    if a.repo:
        set_anchor(adb, pkg, a.repo, app, tg["url"], tg["sha256"], tg["versionCode"])
    if confirm(f"Delete the built APK ({mb(tg['size'])}) and the patch file to free space?"):
        for p in (final, final + ".sha256", path, *([enc] if enc else [])):
            os.remove(p)
            log(f"  removed {p}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Fail as e:
        log(ad.colored(f"  error: {e}", "31"))
        sys.exit(e.code)
    except KeyboardInterrupt:
        log("\n  interrupted; rerun to continue")
        sys.exit(130)
