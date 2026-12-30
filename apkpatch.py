"""apkpatch - the binary-patch engine of apd (koedx/apkdelta): rebuild an APK byte-exactly from an installed
older version plus an .apkpatch file. The command line is apd.py (`apd upgrade`, `apd install FILE`, `apd anchor`).

The patch carries the target's ZIP metadata, per-entry deflate levels and zstd deltas of changed entries
against the installed (seed) app's contents. Seed entries are read from the installed split APKs over adb.
Any seed entry that does not match is fetched from the target URL by HTTP Range instead.
Result is checked against the target's SHA-256 before install; Android verifies the signature.
Published patches are age-encrypted (PATCH.apkpatch.age) and decrypted with ~/.config/apkdelta/age-key.txt.
Needs: python3 (stock zlib), zstd and age (pkg install zstd age), adb, gh (anchor and workflow).
"""
import hashlib, json, lzma, os, re, shutil, subprocess, sys, tarfile, time, types, urllib.request, zlib

CHUNK = 1 << 20
MARGIN = 64 * 1024 * 1024

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import apkdelta as ad
import bspatch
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
                                                       "User-Agent": ad.AGENT})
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
    """Scheduled workflows in public repos stop after 60 days without activity; enabling is a no-op otherwise.
    Best effort: a missing gh only warns."""
    try:
        rc, out = gh("workflow", "enable", f"{app}.yml", "--repo", repo)
    except Fail as e:
        warn(f"workflow {app}.yml not re-enabled: {e}")
        return
    log(f"  workflow {app}.yml: " + ("enabled" if rc == 0 else f"could not enable ({out[:200]})"))




def fetch_patch(rel, root, rates=None, final=None):
    """Download a patch asset (resumable, digest-checked) to `final`, default <root>/<tag>/<name>."""
    final = final or os.path.join(root, rel["tag"], rel["name"])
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


def set_anchor(adb, pkg, repo, app, url=None, want_sha=None, want_vc=None):
    """Assert the installed build and report it to CI: the repo variable <APP>_ANCHOR. CI patches from its own
    recent builds anyway and from the reported one whatever its age, so the report is a hint. After an
    upgrade (want_*) a report that fails is only a warning. By hand or as a request for a patch it is an
    error, and the workflow is started. Without url CI finds the build in the archive by its versionCode."""
    after = bool(want_sha or want_vc)
    banner("Assert install and report it to CI" if after else "Report the installed build to CI")
    vc, paths, sha, size = installed_state(adb, pkg)
    log(f"  installed versionCode {vc}, {len(paths)} APK file(s), base.apk sha256 {sha}")
    if len(paths) != 1:
        raise Fail("the installed app still has split APKs; it is not a single archive APK", 4)
    if (want_sha and sha != want_sha) or (want_vc and vc != want_vc):
        raise Fail("the installed APK is not the build this patch produced; not reported to CI", 4)
    var = app.upper().replace("-", "_") + "_ANCHOR"
    build = {"versionCode": vc, "sha256": sha, "size": size, **({"url": url} if url else {})}
    body = json.dumps(build, separators=(",", ":"))
    try:
        rc, out = gh("variable", "set", var, "--repo", repo, "--body", body)
        if rc != 0:
            raise Fail(f"could not set {var} on {repo}: {out[:300]}", 3)
    except Fail as e:
        if not after:
            raise
        warn(f"installed, but not reported to CI: {e}. The next upgrade doesn't depend on it")
        return
    log(f"  {var} = {body}")
    if after:
        return              # CI's next daily run patches from this build in any case
    rc, out = gh("workflow", "run", f"{app}.yml", "--repo", repo)
    log(f"  workflow {app}.yml: " + ("started" if rc == 0 else f"not started ({out[:200]})"))


# ---------------------------------------------------------------- release patches (format 2, bspatch.py)

def readable_here(inst):
    """True when this process can open the installed base.apk itself. On the tablet Termux can (the path
    comes from adb); on another device, or without permission, it is copied over adb instead."""
    try:
        with open(inst["path"], "rb") as f:
            return os.fstat(f.fileno()).st_size == inst["size"]
    except OSError:
        return False


def open_installed(path, adb):
    """The installed APK as a seed, opened directly when possible. A staged patch reads thousands of entries, and
    over adb each takes two calls of 0.1 to 0.2 s: that made a Firefox rebuild on the tablet last 21 minutes."""
    seed = ad.Seed(path, adb)
    return LocalSeed(path) if readable_here({"path": path, "size": seed.size}) else seed


def pick_release_patch(rel, inst, adb):
    """The release's patch made from the installed base.apk, or None."""
    if not rel.get("patches"):
        return None
    try:
        sha = ad.installed_sha(adb, inst)
    except SeedFail as e:
        warn(f"release patches skipped: {e}")
        return None
    return next((p for p in rel["patches"] if sha.startswith(p["src"])), None)


def release_patch_space(rel, patch, inst):
    """Free bytes a release patch needs: the patch, the new APK, and a copy of the old one if unreadable here."""
    return patch["size"] + rel["size"] + (0 if readable_here(inst) else inst["size"]) + MARGIN


def apply_release_patch(rel, patch, final, inst, adb, rates):
    """Fetch the patch and rebuild the release APK at `final`, checked against the release digest. Raises
    Fail 4 or SeedFail when the patch cannot be used (the caller falls back); a network Fail keeps the
    partial patch for a rerun."""
    path = os.path.join(os.path.dirname(final), patch["name"])
    new, copy = final + ".patched.part", final + ".old.part"
    fetch_patch(dict(patch, token=patch.get("token")), None, rates, path)
    banner("Rebuild from the patch")
    try:
        man = bspatch.read_manifest(path)
        if (man["target"]["sha256"], man["target"]["size"]) != (rel["sha"], rel["size"]):
            raise bspatch.PatchError("the patch builds another APK than this release's")
        if man["source"]["sha256"] != ad.installed_sha(adb, inst):
            raise bspatch.PatchError("the patch starts from another build than the installed one")
        old = inst["path"]
        if readable_here(inst):
            log(f"  source: {old} (read directly)")
        else:
            log(f"  source: {old} (copied over adb)")
            seed = ad.Seed(old, adb)
            prog = ad.Progress(seed.size, "copying")
            with open(copy, "wb") as f:
                seed.stream(0, seed.size, lambda b: (f.write(b), prog.add(len(b))))
            prog.finish()
            old = copy
        prog, t0 = ad.Progress(rel["size"], "rebuilding"), time.monotonic()
        try:
            bspatch.apply(path, old, new, prog.add)
        finally:
            prog.finish()
        took = time.monotonic() - t0
        rates.update({"patch_Bps": rel["size"] / max(took, 1e-3)})
        with open(final + ".sha256", "w") as f:
            f.write(f"{rel['sha']} {rel['size']}\n")
        os.replace(new, final)
    except bspatch.PatchError as e:
        os.remove(path)
        raise Fail(str(e), 4)
    finally:
        for p in (new, copy):
            if os.path.exists(p):
                os.remove(p)
    os.remove(path)             # spent: the APK is built and verified
    log(f"  OK sha256 {rel['sha']} in {took:.1f} s")
    log(f"  {final}")
    log(f"  bandwidth : {ad.savings(patch['size'], rel['size'])}")


# ---------------------------------------------------------------- load, prepare, execute (no prompts)

def load(path, identity):
    """Decrypt (.age) and open a patch, check its format and this Python's zlib. The caller prompts."""
    if not shutil.which("zstd"):
        raise Fail("zstd not found (pkg install zstd)", 2)
    enc = None
    if path.endswith(".age"):
        enc, path = path, decrypt(path, identity)
    t = tarfile.open(path, "r:")
    man = json.loads(lzma.decompress(t.extractfile("manifest.json.xz").read()))
    if man.get("format") == bspatch.FORMAT:
        raise Fail("this is a release patch (format 2): apd upgrade <app> fetches and applies it by itself", 2)
    if man.get("format") != 1:
        raise Fail(f"unsupported patch format {man.get('format')}", 2)
    tg = man["target"]
    log(f"  patch : {path} ({mb(os.path.getsize(path))})")
    log(f"  seed  : {man['package']} versionCode {man['seed']['versionCode']}")
    log(f"  target: versionCode {tg['versionCode']}, {tg['name']} ({mb(tg['size'])}), build {tg['tag']}")
    log(f"  bandwidth: {ad.savings(os.path.getsize(enc or path), tg['size'])} (patch vs full APK)")
    zlib_selftest(man["zlib_selftest"])
    return types.SimpleNamespace(path=path, enc=enc, t=t, man=man, tg=tg, pkg=man["package"], app=man.get("app"))


def prepare(p, adb, seed_apks, root, no_install, app=None):
    """Checks before a rebuild: the installed seed's versionCode and certificate (unless --seed-apk with
    --no-install), free space. Returns the plan, or None when the target is already installed."""
    app = p.app or app or "patch"
    tg = p.tg
    outdir = os.path.join(root, app, tg["tag"])
    os.makedirs(outdir, exist_ok=True)
    final = os.path.join(outdir, tg["name"])
    paths = []
    if not no_install or not seed_apks:
        if adb is None:
            raise Fail("no adb device: the installed app is the seed (or pass --seed-apk with --no-install)", 2)
        vc = installed_version(adb, p.pkg)
        log(f"  installed versionCode: {vc}")
        if vc == tg["versionCode"]:
            log("  target version already installed")
            return None
        if vc != p.man["seed"]["versionCode"]:
            raise Fail(f"installed versionCode {vc} is not this patch's seed ({p.man['seed']['versionCode']})", 2)
        paths = [l.strip()[8:] for l in adb.text(f"pm path {p.pkg}").splitlines() if l.strip().startswith("package:")]
        base = next(x for x in paths if x.endswith("/base.apk"))
        bs = open_installed(base, adb)
        certs = ad.signer_certs(bs, *ad.parse_zip(bs, bs.size))
        ad.show_certs(certs)
        if tg["cert_sha256"] not in certs:
            raise Fail("the installed app is signed with a different certificate than the target, so Android "
                       "would refuse this update (it would need an uninstall, which deletes the app's data)", 2)
        log("  certificate matches the target's")
    sources = [LocalSeed(x) for x in seed_apks] if seed_apks else [open_installed(x, adb) for x in paths]
    direct = all(isinstance(x, LocalSeed) for x in sources)
    log("  source: " + ("read directly" if direct else "read over adb, entry by entry (slow for a large app)"))
    seeds = SeedIndex(sources)
    done = os.path.exists(final) and ad.verify(final, tg["size"], tg["sha256"])
    big = max([e["size"] + e["seed_size"] for e in p.man["plan"] if e.get("src") == "big"] or [0])
    s = p.man["sizes"]
    need = 0 if done else tg["size"] + big + s["small_old"] + s["small_new"] + s["new"] + s["meta"] + MARGIN
    banner("Plan")
    log(f"  output : {final}" + ("  (already built and verified)" if done else ""))
    log(f"  disk   : need {mb(need)} (incl. 64 MB margin), free {mb(free_bytes(outdir))}")
    if need > free_bytes(outdir):
        raise Fail("not enough free space", 2)
    steps = [] if done else ["read the installed app's files" + ("" if direct else " over adb"),
                             "rebuild the target APK"]
    return types.SimpleNamespace(final=final, part=final + ".part", tmp=os.path.join(outdir, ".apkpatch-tmp"),
                                 seeds=seeds, done=done, steps=steps)


def execute(p, pl, adb, no_install, rates, reopen=None):
    """Rebuild (unless already built), verify, and install unless no_install. Returns the APK path."""
    tg = p.tg
    if not pl.done:
        shutil.rmtree(pl.tmp, ignore_errors=True)
        os.makedirs(pl.tmp)
        t0 = time.monotonic()
        try:
            stats = build(p.t, p.man, pl.seeds, pl.part, pl.tmp)
        finally:
            shutil.rmtree(pl.tmp, ignore_errors=True)
        rates.update({"rebuild_Bps": tg["size"] / max(time.monotonic() - t0, 1e-3)})
        banner("Verify")
        if not ad.verify(pl.part, tg["size"], tg["sha256"]):
            os.remove(pl.part)
            raise Fail("rebuilt APK does not match the target SHA-256; removed it", 4)
        os.replace(pl.part, pl.final)
        with open(pl.final + ".sha256", "w") as f:
            f.write(f"{tg['sha256']} {tg['size']}\n")
        log(f"  OK sha256 {tg['sha256']}")
        log(f"  {pl.final}")
        used = os.path.getsize(p.enc or p.path) + stats.get("fetched", 0)
        log(f"  bandwidth: {ad.savings(used, tg['size'])} (patch"
            + (f" + {mb(stats['fetched'])} fetched by range" if stats.get("fetched") else "") + ")")
    if not no_install:
        ad.install(types.SimpleNamespace(serial=adb.serial, reopen=reopen), p.pkg, pl.final)
    return pl.final


def cleanup_files(p, final):
    """What a finished patch update leaves behind: the built APK and the patch file(s)."""
    return [final, final + ".sha256", p.path, *([p.enc] if p.enc else [])]


if __name__ == "__main__":
    sys.exit("apkpatch.py is the patch engine of apd; run apd.py (the apd fish function)")
