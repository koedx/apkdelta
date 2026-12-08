#!/usr/bin/env python3
"""apkdelta - install or update an APK from a GitHub release over a constrained connection.

An update is rebuilt from the installed APK (the "seed", read through adb exec-out) plus single-range
fetches of what changed, then verified against the release asset's SHA-256 digest. Design: docs/design.md.

Logs go to stderr. The only stdout output is the path of a verified APK (with --check: the names of apps
that have an update, one per line).
Exit codes: 0 ok (including a declined prompt), 1 install failed, 2 preflight/usage, 3 network,
4 verification failed, 100 --check found an update, 130 interrupted.
"""
import argparse, datetime, fnmatch, hashlib, http.client, json, os, re, shlex, shutil, struct
import statistics, subprocess, sys, time, zlib
import urllib.error, urllib.parse, urllib.request

try:
    import tomllib
except ImportError:  # pragma: no cover
    sys.exit("apkdelta needs Python 3.11 or newer (tomllib)")

APP_VERSION = "0.5.0"
REVISION_DATE = "2026-12-08"

MIN_COPY = 64 * 1024        # copy segments smaller than this are fetched instead
LINK_WEIGHT = 2.0           # a second of downloading counts this much: the link is shared, others wait too
MAX_DELTA_PCT = 90          # a delta must fetch at most this share of the bytes still needed
RATE_DEFAULTS = {           # used until measured; slow-link guesses, so an unknown link leans to delta
    "rtt_s": 1.0,           # one range request's setup and time to first byte
    "bw_Bps": 200e3,        # download speed
    "seed_Bps": 20e6,       # reading the installed APK through adb exec-out
    "spawn_s": 0.15,        # one adb exec-out call (tablet: 0.11-0.16 s, 2026-12-08)
    "rebuild_Bps": 5e6,     # apkpatch: target bytes rebuilt per second (adb reads, zstd, recompression)
}
EWMA = 0.25                 # weight of a new measurement in the stored average
RATES_FORMAT = 2            # 2: spawn_s measured with dd seed reads (format 1 included tail's skip time)
CHUNK = 1 << 20
SEED_BS = 65536             # dd block size for seed reads; skip= seeks, so a read costs the same at any offset
MARGIN = 64 * 1024 * 1024   # free-space margin on top of the bytes still to be written
GIB = 1 << 30
AGENT = f"apkdelta/{APP_VERSION}"
LOOPBACK = ("localhost:5555", "127.0.0.1:5555", "emulator-5554")
NET_ERRORS = (urllib.error.URLError, http.client.HTTPException, OSError)


def log(msg=""):
    print(msg, file=sys.stderr, flush=True)


def colored(msg, code):
    return f"\033[{code}m{msg}\033[0m" if sys.stderr.isatty() else msg


def warn(msg):
    log(colored(f"  ! {msg}", "33"))


def banner(title):
    log(colored(f"\n===== {title} =====", "1"))


def savings(used, full):
    """One line comparing network bytes with the full APK, e.g. for the plan and the final summary."""
    saved = max(full - used, 0)
    pct = 100.0 * saved / full if full else 0.0
    return colored(f"{mb(used)} of a {mb(full)} full download: saves {mb(saved)} ({pct:.0f}%)",
                   "32" if saved else "33")


def confirm(question):
    """Question on its own line (red), short [y/N] below. EOF or anything but y/yes means no."""
    log()
    log(colored(question, "31"))
    print("[y/N] ", end="", file=sys.stderr, flush=True)
    answer = sys.stdin.readline()
    if not sys.stdin.isatty():
        log(answer.strip())
    return answer.strip().lower() in ("y", "yes")


def mb(n):
    return f"{n / 1e6:.1f} MB"


def rate(n):
    return f"{n / 1e3:.0f} kB/s" if n < 1e6 else f"{n / 1e6:.1f} MB/s"


def clean(text):
    """Make untrusted text safe to print on a terminal."""
    return "".join(c if c.isprintable() else "?" for c in str(text))


class Fail(Exception):
    def __init__(self, msg, code=3):
        super().__init__(msg)
        self.code = code


class SeedFail(Fail):
    """Problem with adb or the installed APK; recoverable by a full download."""


class Progress:
    """Visible progress: bar, percent, bytes, speed, ETA. \\r-redraw on a terminal, a line per 10% otherwise."""
    def __init__(self, total, label, start=0):
        self.total, self.label, self.done, self.base = total, label, start, start
        self.t0 = self.last = time.monotonic()
        self.tty, self.step, self.open = sys.stderr.isatty(), -1, False

    def add(self, n):
        self.done += n
        now = time.monotonic()
        if now - self.last >= 0.5 or self.done >= self.total:
            self.last = now
            self._show(now)

    def _show(self, now):
        pct = 100.0 * self.done / self.total if self.total else 100.0
        rate = (self.done - self.base) / max(now - self.t0, 1e-6)
        eta = (self.total - self.done) / rate if rate > 0 else 0
        line = (f"  {self.label} [{'#' * int(pct // 5):<20}] {pct:5.1f}%  "
                f"{self.done / 1e6:.1f}/{mb(self.total)}  {rate / 1e6:.2f} MB/s  ETA {int(eta // 60)}m{int(eta % 60):02d}s")
        if self.tty:
            sys.stderr.write("\r" + line + "\x1b[K")
            sys.stderr.flush()
            self.open = True
        elif int(pct // 10) != self.step:
            self.step = int(pct // 10)
            log(line)

    def finish(self):
        """End an in-place line so that the next log message starts on its own line."""
        if self.open:
            log()
            self.open = False


# ---------------------------------------------------------------- per-app config

def load_config(apps_dir, app):
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", app):
        raise Fail(f"invalid app name {clean(app)!r}", 2)
    path = os.path.join(apps_dir, f"{app}.toml")
    if not os.path.isfile(path):
        known = ", ".join(list_apps(apps_dir)) or "none"
        raise Fail(f"no config {path} (configured apps: {known})", 2)
    try:
        with open(path, "rb") as f:
            cfg = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise Fail(f"{path}: {e}", 2)
    if "patches" in cfg:
        return _patch_config(path, cfg)
    cfg["kind"] = "release"
    unknown = set(cfg) - {"repo", "asset", "package", "latest", "private", "kind"}
    if unknown:
        raise Fail(f"{path}: unknown key(s) {sorted(unknown)}", 2)
    cfg.setdefault("latest", "newest")
    cfg.setdefault("private", False)
    if not isinstance(cfg["private"], bool):
        raise Fail(f"{path}: key 'private' must be true or false", 2)
    rules = {"repo": REPO_RX, "asset": r"[^/\\]+", "package": PACKAGE_RX, "latest": r"newest|run-number"}
    _check_keys(path, cfg, rules)
    return cfg


REPO_RX = r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+"
PACKAGE_RX = r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+"


def _check_keys(path, cfg, rules):
    for key, rx in rules.items():
        if not isinstance(cfg.get(key), str) or not re.fullmatch(rx, cfg[key]):
            raise Fail(f"{path}: key '{key}' is missing or invalid (must match {rx})", 2)


def _patch_config(path, cfg):
    """An app updated by apkpatch: `patches` names the repo whose releases stage the patches;
    the patch series is the app name."""
    unknown = set(cfg) - {"patches", "package"}
    if unknown:
        raise Fail(f"{path}: unknown key(s) {sorted(unknown)} (a patches app has only patches and package)", 2)
    _check_keys(path, cfg, {"patches": REPO_RX, "package": PACKAGE_RX})
    cfg["kind"] = "patch"
    return cfg


def list_apps(apps_dir):
    try:
        return sorted(f[:-5] for f in os.listdir(apps_dir) if f.endswith(".toml"))
    except OSError:
        return []


# ---------------------------------------------------------------- HTTP

TOKEN_ENV = ("APKDELTA_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")


def github_token():
    """Token for a private repo: APKDELTA_TOKEN, GH_TOKEN or GITHUB_TOKEN, else `gh auth token`.
    It is sent only to the GitHub API host, never to the download host, and never logged."""
    for name in TOKEN_ENV:
        if os.environ.get(name, "").strip():
            log(f"  GitHub token: from ${name}")
            return os.environ[name].strip()
    gh = shutil.which("gh")
    if gh:
        try:
            p = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            p = None
        if p and p.returncode == 0 and p.stdout.strip():
            log("  GitHub token: from `gh auth token`")
            return p.stdout.strip()
    raise Fail("this app's repo is private and no GitHub token was found: set GH_TOKEN (or APKDELTA_TOKEN), "
               "or log in with `gh auth login`", 2)


def api_headers(token, accept="application/vnd.github+json"):
    h = {"Accept": accept, "User-Agent": AGENT, "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def http_json(url, token=None):
    req = urllib.request.Request(url, headers=api_headers(token))
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        hint = {401: " (the GitHub token was rejected; renew it)",
                404: " (no such repo or release" + (", or the token can't read this repo)" if token else
                                                    "; for a private repo set private = true in its config)"),
                403: " (possibly the unauthenticated API rate limit; try again later)",
                429: " (API rate limit; try again later)"}.get(e.code, "")
        raise Fail(f"GitHub API returned {e.code} for {url}{hint}")
    except (*NET_ERRORS, ValueError) as e:
        raise Fail(f"GitHub API unreachable: {e}")


def resolve(url, token=None):
    """Follow redirects manually and return the final (signed) URL. With a token, [url] is the API
    asset URL: only that first request carries the token; the signed URL it redirects to does not."""
    opener = urllib.request.build_opener(_NoRedirect)
    cur = url
    for hop in range(5):
        headers = {"User-Agent": AGENT, "Range": "bytes=0-0"}
        if token and hop == 0:
            headers.update(api_headers(token, "application/octet-stream"))
        req = urllib.request.Request(cur, headers=headers)
        try:
            with opener.open(req, timeout=30):
                return cur
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                cur = urllib.parse.urljoin(cur, e.headers["Location"])
                continue
            raise
    raise Fail("too many redirects")


class Remote:
    """Single-range reader with URL re-resolution and retry."""

    def __init__(self, page_url, token=None):
        self.page_url = page_url
        self.token = token
        self.url = None
        self.requests = 0
        self.bytes = 0
        self.ttfb = []          # seconds from sending a request to its response headers
        self.body = []          # (bytes, seconds) of each completed response body

    def stream(self, start, end, sink, tries=5):
        """Fetch bytes [start, end) with ONE Range header, calling sink(bytes). Resumes on error."""
        pos = start
        attempt = 0
        while pos < end:
            try:
                if self.url is None or attempt > 0:
                    log("  resolving release URL ...")
                    self.url = resolve(self.page_url, self.token)
                    if self.token and self.url == self.page_url:
                        raise Fail("GitHub served the private asset without a redirect; not supported", 3)
                req = urllib.request.Request(self.url, headers={
                    "Range": f"bytes={pos}-{end - 1}", "User-Agent": AGENT})
                self.requests += 1
                t0 = time.monotonic()
                with urllib.request.urlopen(req, timeout=60) as r:
                    t1 = time.monotonic()
                    self.ttfb.append(t1 - t0)
                    first = pos
                    if r.status != 206:
                        raise Fail(f"expected 206, got {r.status} (server ignored Range)")
                    cr = r.headers.get("Content-Range", "")
                    if not cr.startswith(f"bytes {pos}-"):
                        raise Fail(f"unexpected Content-Range '{cr}' for start {pos}")
                    while pos < end:
                        try:
                            b = r.read(min(CHUNK, end - pos))
                        except NET_ERRORS as e:
                            raise urllib.error.URLError(e)
                        if not b:
                            break
                        try:
                            sink(b)
                        except OSError as e:    # a local write error is not a network error
                            raise Fail(f"local write failed: {e}", 2)
                        pos += len(b)
                        self.bytes += len(b)
                    if pos == end:
                        self.body.append((pos - first, time.monotonic() - t1))
                if pos < end:
                    raise urllib.error.URLError("short read")
            except NET_ERRORS as e:
                attempt += 1
                if attempt >= tries:
                    raise Fail(f"network failure at byte {pos}: {e}")
                log()
                warn(f"{e}; retry {attempt}/{tries - 1} from byte {pos} in {2 * attempt}s")
                time.sleep(2 * attempt)

    def read(self, start, n):
        buf = bytearray()
        self.stream(start, start + n, buf.extend)
        return bytes(buf)


class LocalFile:
    def __init__(self, path):
        self.path = path
        self.size = os.path.getsize(path)

    def read(self, start, n):
        with open(self.path, "rb") as f:
            f.seek(start)
            return f.read(n)


# ---------------------------------------------------------------- adb

class Adb:
    """Thin adb client wrapper. Bulk data goes through `exec-out`; text answers through `shell`.
    adb never gets our stdin, so it cannot swallow the answer to a prompt."""

    def __init__(self, serial=None):
        self.exe = shutil.which("adb")
        if not self.exe:
            raise SeedFail("adb not found in PATH (pkg install android-tools)")
        self.serial = serial or os.environ.get("ANDROID_SERIAL") or self._pick()
        log(f"  adb device: {self.serial}")

    def _run(self, args):
        return subprocess.run([self.exe, *args], stdin=subprocess.DEVNULL, capture_output=True)

    def _devices(self):
        out = self._run(["devices"]).stdout.decode(errors="replace")
        return [p[0] for p in (line.split() for line in out.splitlines()) if len(p) >= 2 and p[1] == "device"]

    def _pick(self):
        devs = self._devices()
        if not devs:
            log("  no online adb device; trying: adb connect localhost:5555")
            self._run(["connect", "localhost:5555"])
            devs = self._devices()
        log(f"  adb devices online: {devs}")
        if not devs:
            raise SeedFail("no online adb device (try: adb connect localhost:5555)")
        for name in LOOPBACK:
            if name in devs:
                return name
        if len(devs) == 1:
            return devs[0]
        raise SeedFail(f"several adb devices online {devs}; pass --serial or set ANDROID_SERIAL")

    def base(self):
        return [self.exe, "-s", self.serial]

    def text(self, cmd):
        p = self._run(["-s", self.serial, "shell", cmd])
        out = p.stdout.decode(errors="replace").strip()
        err = p.stderr.decode(errors="replace").strip()
        log(f"  adb shell `{cmd}` exit={p.returncode}")
        if p.returncode != 0:
            raise SeedFail(f"adb shell failed (exit {p.returncode}) running `{cmd}`: {err or out or 'no output'}")
        return out

    def installed_apk(self, pkg):
        """Path of the installed base.apk, or None if the package is not installed."""
        if f"package:{pkg}" not in [l.strip() for l in self.text(f"pm list packages {pkg}").splitlines()]:
            return None
        out = self.text(f"pm path {pkg}")
        paths = [l.strip()[8:] for l in out.splitlines() if l.strip().startswith("package:")]
        if not paths:
            raise SeedFail(f"{pkg} is listed but `pm path` returned no path")
        return next((p for p in paths if p.endswith("/base.apk")), paths[0])

    def version(self, pkg):
        """(versionName, versionCode) of an installed package; the first block wins (the active one)."""
        out = self.text(f"dumpsys package {pkg} | grep -E 'versionCode=|versionName='")
        name = re.search(r"versionName=(\S+)", out)
        code = re.search(r"versionCode=(\d+)", out)
        return (clean(name.group(1)) if name else None), (int(code.group(1)) if code else None)

    def sha256(self, path):
        """SHA-256 of a device file computed on the device (toybox sha256sum), or None if that fails."""
        try:
            out = self.text(f"sha256sum {shlex.quote(path)}")
        except SeedFail as e:
            warn(f"on-device sha256sum failed ({e}); hashing over adb instead")
            return None
        m = re.match(r"([0-9a-f]{64})\s", out + " ")
        return m.group(1) if m else None


class Seed:
    def __init__(self, path, adb):
        self.path, self.adb = path, adb
        txt = adb.text(f"stat -c %s {shlex.quote(path)}")
        try:
            self.size = int(txt.split()[0])
        except (ValueError, IndexError):
            raise SeedFail(f"could not read size of {path} via adb stat; got {txt!r}")
        self.spawns = []        # seconds per small exec-out read (mostly the call itself)
        self.body = []          # (bytes, seconds) of each completed stream

    def _cmd(self, start, n):
        """dd reading whole blocks around [start, start+n), and how many leading bytes to drop.
        toybox `tail -c +N` reads through the first N bytes; dd's skip= seeks. Block-aligned because the
        tablet's toybox 0.8.0 dd has no iflag=skip_bytes."""
        skip, head = divmod(start, SEED_BS)
        count = -(-(head + n) // SEED_BS)
        return f"dd if={shlex.quote(self.path)} bs={SEED_BS} skip={skip} count={count} 2>/dev/null", head

    def read(self, start, n):
        t0 = time.monotonic()
        cmd, head = self._cmd(start, n)
        p = self.adb._run(["-s", self.adb.serial, "exec-out", cmd])
        if n <= MIN_COPY:
            self.spawns.append(time.monotonic() - t0)
        data = p.stdout[head:head + n]
        if p.returncode != 0 or len(data) != n:
            raise SeedFail(f"seed read wrong: wanted {n}, got {len(data)} at {start}, rc {p.returncode}")
        return data

    def stream(self, start, end, sink):
        cmd, drop = self._cmd(start, end - start)
        p = subprocess.Popen(self.adb.base() + ["exec-out", cmd],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        got, t0 = 0, time.monotonic()
        try:
            while True:
                b = p.stdout.read(CHUNK)
                if not b:
                    break
                if drop:
                    b, drop = b[drop:], max(drop - len(b), 0)
                b = b[:end - start - got]       # whole blocks: bytes past the end are read and discarded
                if b:
                    got += len(b)
                    sink(b)
            p.wait()
            if got != end - start or p.returncode != 0:
                err = p.stderr.read(300).decode(errors="replace").strip()
                raise SeedFail(f"seed stream wrong: wanted {end - start}, got {got}, rc {p.returncode}; stderr={err!r}")
            self.body.append((got, time.monotonic() - t0))
        finally:
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdout.close()
            p.stderr.close()


# ---------------------------------------------------------------- zip parsing and planning

def parse_zip(src, size):
    """Return (entries, cd_off, region_end). entries: name -> dict. Raises Fail on zip64 or damage."""
    try:
        n = min(size, 65535 + 22)
        tail = src.read(size - n, n)
        i = tail.rfind(b"PK\x05\x06")
        if i < 0:
            raise Fail("no zip end-of-central-directory record", 4)
        (_, _, _, nent, _, cd_size, cd_off, _) = struct.unpack("<IHHHHIIH", tail[i:i + 22])
        if cd_off == 0xFFFFFFFF or nent == 0xFFFF:
            raise Fail("zip64 not supported", 4)
        if cd_off + cd_size > size:
            raise Fail("central directory outside the file", 4)
        cd = src.read(cd_off, cd_size)
        ents, p = {}, 0
        for _ in range(nent):
            (sig, _, _, flags, method, _, _, crc, csize, usize, nl, el, cl, _, _, _, loff) = \
                struct.unpack("<IHHHHHHIIIHHHHHII", cd[p:p + 46])
            if sig != 0x02014B50:
                raise Fail("bad central directory entry", 4)
            name = cd[p + 46:p + 46 + nl]
            ents[name] = dict(flags=flags, method=method, crc=crc, csize=csize, usize=usize, off=loff)
            p += 46 + nl + el + cl
        # APK Signing Block sits between the last entry and the central directory.
        region_end = cd_off
        if cd_off >= 24:
            tl = src.read(cd_off - 24, 24)
            if tl[8:] == b"APK Sig Block 42":
                region_end = cd_off - struct.unpack("<Q", tl[:8])[0] - 8
                if not 0 <= region_end <= cd_off - 32:
                    raise Fail("bad APK signing block size", 4)
    except struct.error as e:
        raise Fail(f"damaged zip structure: {e}", 4)
    # entry regions: [off, next off) ; last one ends at region_end
    offs = sorted(e["off"] for e in ents.values())
    nxt = {o: (offs[k + 1] if k + 1 < len(offs) else region_end) for k, o in enumerate(offs)}
    for e in ents.values():
        e["end"] = nxt[e["off"]]
    return ents, cd_off, region_end


def plan(new, seed, new_size):
    """Return ordered segments [(kind, start, end, seed_off)] covering [0, new_size)."""
    reuse = []
    for name, e in sorted(new.items(), key=lambda kv: kv[1]["off"]):
        s = seed.get(name)
        if (s and s["crc"] == e["crc"] and s["csize"] == e["csize"] and s["usize"] == e["usize"]
                and s["method"] == e["method"] and s["flags"] == e["flags"]
                and s["end"] - s["off"] == e["end"] - e["off"]):
            reuse.append((e["off"], e["end"], s["off"]))
    # coalesce contiguous in both files
    runs = []
    for a, b, c in reuse:
        if runs and runs[-1][1] == a and runs[-1][2] + (runs[-1][1] - runs[-1][0]) == c:
            runs[-1][1] = b
        else:
            runs.append([a, b, c])
    runs = [r for r in runs if r[1] - r[0] >= MIN_COPY]
    segs, pos = [], 0
    for a, b, c in runs:
        if a > pos:
            segs.append(("fetch", pos, a, None))
        segs.append(("copy", a, b, c))
        pos = b
    if pos < new_size:
        segs.append(("fetch", pos, new_size, None))
    return segs


def trim(segs, have):
    """Drop the part of a plan that a partial file of `have` bytes already covers."""
    out = []
    for k, s, e, c in segs:
        if e <= have:
            continue
        if s < have:
            c = c + (have - s) if k == "copy" else None
            s = have
        out.append((k, s, e, c))
    return out


# ---------------------------------------------------------------- is a delta worth it (cost model)

class Rates:
    """Link and device speeds for the cost model, kept in <cache root>/rates.json as moving averages.
    APKDELTA_RATES="bw_Bps=150000,rtt_s=1.5" pins values (no learning for those keys)."""

    def __init__(self, root):
        self.path = os.path.join(os.path.abspath(root), "rates.json")
        stored = read_json(self.path)
        self.data = {k: v for k, v in stored.items()
                     if k in RATE_DEFAULTS and isinstance(v, (int, float)) and v > 0}
        if stored.get("format") != RATES_FORMAT:
            self.data.pop("spawn_s", None)
        self.utc = read_json(self.path).get("utc")
        self.pinned = {}
        for item in filter(None, os.environ.get("APKDELTA_RATES", "").split(",")):
            k, _, v = item.partition("=")
            try:
                if k.strip() in RATE_DEFAULTS and float(v) > 0:
                    self.pinned[k.strip()] = float(v)
                    continue
            except ValueError:
                pass
            warn(f"APKDELTA_RATES: ignoring {clean(item)!r}")

    def current(self, remote=None, seed=None):
        """(rates, sources): pinned, else this run's samples (round trip, adb call), else stored, else default."""
        r, src = {}, {}
        for k, d in RATE_DEFAULTS.items():
            if k in self.pinned:
                r[k], src[k] = self.pinned[k], "pinned"
            elif k in self.data:
                r[k], src[k] = self.data[k], "measured"
            else:
                r[k], src[k] = d, "default"
        for k, samples in (("rtt_s", remote.ttfb if remote else []), ("spawn_s", seed.spawns if seed else [])):
            if k not in self.pinned and len(samples) >= 2:
                r[k], src[k] = statistics.median(samples), "this run"
        return r, src

    def describe(self, remote=None, seed=None):
        r, src = self.current(remote, seed)
        return (f"round trip {r['rtt_s']:.2f} s ({src['rtt_s']}), download {rate(r['bw_Bps'])} ({src['bw_Bps']}), "
                f"adb read {rate(r['seed_Bps'])} ({src['seed_Bps']}), adb call {r['spawn_s']:.2f} s "
                f"({src['spawn_s']})" + (f"; stored {clean(self.utc)}" if self.utc else ""))

    def learn(self, remote=None, seed=None):
        new = {}
        if remote and remote.ttfb:
            new["rtt_s"] = statistics.median(remote.ttfb)
        big = [(b, t) for b, t in (remote.body if remote else []) if b >= 256 * 1024 and t > 0]
        if big:
            new["bw_Bps"] = sum(b for b, _ in big) / sum(t for _, t in big)
        if seed and seed.spawns:
            new["spawn_s"] = statistics.median(seed.spawns)
        big = [(b, t) for b, t in (seed.body if seed else []) if b >= (1 << 20) and t > 0]
        if big:
            new["seed_Bps"] = sum(b for b, _ in big) / sum(t for _, t in big)
        self.update(new)

    def update(self, new):
        new = {k: v for k, v in new.items() if k not in self.pinned and v > 0}
        if not new:
            return
        for k, v in new.items():
            old = self.data.get(k)
            self.data[k] = v if old is None else old + EWMA * (v - old)
        self.utc = utcnow()
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            write_json(self.path, {**self.data, "format": RATES_FORMAT, "utc": self.utc})
        except OSError as e:
            warn(f"could not save {self.path}: {e}")


def cost(segs, r, w=LINK_WEIGHT):
    """Seconds a plan costs: per range request its round trip plus w x its download time; per seed copy
    one adb call plus its read time. Download time is weighted because the link is shared."""
    t = 0.0
    for k, s, e, _ in segs:
        t += r["rtt_s"] + w * (e - s) / r["bw_Bps"] if k == "fetch" else r["spawn_s"] + (e - s) / r["seed_Bps"]
    return t


def _merge_fetches(segs):
    out = []
    for g in segs:
        if g[0] == "fetch" and out and out[-1][0] == "fetch" and out[-1][2] == g[1]:
            out[-1] = ("fetch", out[-1][1], g[2], None)
        else:
            out.append(g)
    return out


def coalesce(segs, r, w=LINK_WEIGHT):
    """Fetch a seed copy instead when that is cheaper: it saves an adb call and, between two fetches, a
    range request, at the price of downloading its bytes. Returns (segs, copies turned into fetches, bytes)."""
    segs, n, nbytes = list(segs), 0, 0
    changed = True
    while changed:
        changed = False
        for i, (k, s, e, _) in enumerate(segs):
            if k != "copy":
                continue
            nf = sum(1 for j in (i - 1, i + 1) if 0 <= j < len(segs) and segs[j][0] == "fetch")
            as_copy = r["spawn_s"] + (e - s) / r["seed_Bps"]
            as_fetch = r["rtt_s"] * (1 - nf) + w * (e - s) / r["bw_Bps"]
            if as_fetch < as_copy:
                segs[i] = ("fetch", s, e, None)
                segs = _merge_fetches(segs)
                n, nbytes, changed = n + 1, nbytes + e - s, True
                break
    return segs, n, nbytes


def verdict(todo, r, w=LINK_WEIGHT, max_pct=MAX_DELTA_PCT):
    """(worth, reason) for a trimmed delta plan against one full download of the same bytes."""
    left = sum(e - s for _, s, e, _ in todo)
    fetch = sum(e - s for k, s, e, _ in todo if k == "fetch")
    if not left:
        return True, "nothing left to fetch"
    pct = 100.0 * fetch / left
    saved = left - fetch
    benefit = w * saved / r["bw_Bps"]
    overhead = cost(todo, r, w) - (r["rtt_s"] + w * fetch / r["bw_Bps"])
    nf = sum(k == "fetch" for k, *_ in todo)
    nc = len(todo) - nf
    detail = (f"saves {mb(saved)}, ~{benefit:.0f} s of shared-link time (x{w:g}), for ~{overhead:.0f} s of "
              f"{nf} range request(s) and {nc} adb read(s)")
    if pct > max_pct:
        return False, f"it would still fetch {pct:.0f}% of the bytes (limit {max_pct}%); {detail}"
    if benefit <= overhead:
        return False, detail
    return True, detail


def patch_verdict(patch, full, r, w=LINK_WEIGHT, max_pct=MAX_DELTA_PCT):
    """(worth, reason) for downloading a patch and rebuilding, against one full download."""
    benefit = w * (full - patch) / r["bw_Bps"]
    overhead = full / r["rebuild_Bps"]
    pct = 100.0 * patch / full if full else 100.0
    detail = (f"saves {mb(full - patch)}, ~{benefit:.0f} s of shared-link time (x{w:g}), "
              f"for ~{overhead:.0f} s of rebuilding")
    if pct > max_pct:
        return False, f"the patch is {pct:.0f}% of the full APK (limit {max_pct}%); {detail}"
    return benefit > overhead, detail


# ---------------------------------------------------------------- signing certificate (display only)

def _lp(buf, off=0):
    """Length-prefixed (uint32) field -> (value, next offset)."""
    n = struct.unpack_from("<I", buf, off)[0]
    if off + 4 + n > len(buf):
        raise ValueError("length-prefixed field overruns its container")
    return buf[off + 4:off + 4 + n], off + 4 + n


def _block_certs(block):
    """APK Signing Block pairs -> [(scheme, certificate DER)]."""
    schemes = {0x7109871A: "v2", 0xF05368C0: "v3", 0x1B93AD61: "v3.1"}
    found, off = [], 0
    while off + 12 <= len(block):
        n, ident = struct.unpack_from("<QI", block, off)
        if n < 4 or off + 8 + n > len(block):
            raise ValueError("bad signing block pair")
        if ident in schemes:
            signers, _ = _lp(block[off + 12:off + 8 + n])
            p = 0
            while p < len(signers):
                signer, p = _lp(signers, p)
                signed, _ = _lp(signer)
                _, q = _lp(signed)                # digests
                certs, _ = _lp(signed, q)
                cert, _ = _lp(certs)              # the first certificate is the signer's
                found.append((schemes[ident], cert))
        off += 8 + n
    return found


def _der(buf, off):
    """DER element at off -> (tag, content start, end)."""
    tag, n, p = buf[off], buf[off + 1], off + 2
    if n & 0x80:
        k = n & 0x7F
        n, p = int.from_bytes(buf[p:p + k], "big"), p + k
    if p + n > len(buf):
        raise ValueError("DER element overruns buffer")
    return tag, p, p + n


def _der_children(buf, start, end):
    while start < end:
        tag, s, e = _der(buf, start)
        yield tag, start, s, e
        start = e


def cert_subject(der):
    names = {b"\x55\x04\x03": "CN", b"\x55\x04\x0a": "O", b"\x55\x04\x0b": "OU",
             b"\x55\x04\x07": "L", b"\x55\x04\x08": "ST", b"\x55\x04\x06": "C"}
    try:
        _, s, e = _der(der, 0)
        _, s, e = _der(der, s)                              # tbsCertificate
        fields = list(_der_children(der, s, e))
        if fields[0][0] == 0xA0:                            # explicit version
            fields = fields[1:]
        _, _, s, e = fields[4]                              # serial, sigAlg, issuer, validity, subject
        out = []
        for _, _, rs, re_ in _der_children(der, s, e):
            for _, _, as_, ae in _der_children(der, rs, re_):
                oid, val = list(_der_children(der, as_, ae))[:2]
                label = names.get(der[oid[2]:oid[3]])
                if label:
                    codec = "utf-16-be" if val[0] == 0x1E else "utf-8"
                    out.append(f"{label}={der[val[2]:val[3]].decode(codec, errors='replace')}")
        return clean(", ".join(out)) or "(no readable subject)"
    except (ValueError, IndexError):
        return "(unreadable subject)"


def _v1_certs(src, ents):
    found = []
    for name, e in ents.items():
        if not re.fullmatch(rb"META-INF/[^/]+\.(RSA|DSA|EC)", name):
            continue
        if e["usize"] > CHUNK or e["csize"] > CHUNK:
            raise ValueError("v1 signature file implausibly large")
        head = src.read(e["off"], 30)
        nl, el = struct.unpack_from("<HH", head, 26)
        data = src.read(e["off"] + 30 + nl + el, e["csize"])
        if e["method"] == 8:
            data = zlib.decompressobj(-15).decompress(data, CHUNK)
        _, s, _ = _der(data, 0)                              # ContentInfo
        _, _, oid_end = _der(data, s)
        _, s, _ = _der(data, oid_end)                        # [0]
        _, s, end = _der(data, s)                            # SignedData
        for tag, _, cs, ce in _der_children(data, s, end):
            if tag == 0xA0:                                  # certificates
                first = next(_der_children(data, cs, ce))
                found.append(("v1", data[first[1]:first[3]]))
                break
    return found


def signer_certs(src, ents, cd_off, region_end):
    """Return {sha256 fingerprint: (subject, [schemes])} as DECLARED by the APK. Not verified here;
    Android verifies the signature at install."""
    try:
        found = []
        if region_end < cd_off:
            found = _block_certs(src.read(region_end + 8, cd_off - region_end - 32))
        if not found:
            found = _v1_certs(src, ents)
    except (struct.error, ValueError, IndexError, StopIteration, zlib.error) as e:
        warn(f"could not parse the signing certificate: {e}")
        return {}
    out = {}
    for scheme, der in found:
        fp = hashlib.sha256(der).hexdigest()
        out.setdefault(fp, (cert_subject(der), []))[1].append(scheme)
    return out


def show_certs(certs):
    banner("Signing certificate (declared by the APK; Android verifies the signature at install)")
    if not certs:
        warn("none could be read")
    for fp, (subject, schemes) in certs.items():
        log(f"  subject : {subject}")
        log(f"  SHA-256 : {':'.join(fp[i:i + 2] for i in range(0, 64, 2)).upper()}")
        log(f"  schemes : {', '.join(schemes)}")


# ---------------------------------------------------------------- releases

DIGEST = re.compile(r"sha256:([0-9a-f]{64})")


def match_asset(rel, pattern):
    hits = [a for a in rel.get("assets", []) if fnmatch.fnmatchcase(a["name"], pattern)]
    if len(hits) > 1:
        raise Fail(f"asset pattern {pattern!r} matches several assets in {clean(rel.get('tag_name'))}: "
                   f"{clean(', '.join(a['name'] for a in hits))}; tighten it", 2)
    if hits and (re.search(r"[/\\]", hits[0]["name"]) or hits[0]["name"].startswith(".")):
        raise Fail(f"unsafe asset name {clean(hits[0]['name'])!r}", 4)
    return hits[0] if hits else None


def describe(tag, asset, private=False):
    m = DIGEST.fullmatch(asset.get("digest") or "")
    if not m:
        raise Fail(f"{clean(asset['name'])} in {clean(tag)} has no SHA-256 digest; refusing it", 4)
    # A private repo's browser URL needs a web login; its API asset URL takes the token.
    url = asset["url"] if private else asset["browser_download_url"]
    return dict(tag=tag, name=asset["name"], size=asset["size"], sha=m.group(1), url=url)


def release_by_tag(api, cfg, tag, token=None):
    rel = http_json(f"{api}/repos/{cfg['repo']}/releases/tags/{urllib.parse.quote(tag, safe='')}", token)
    asset = match_asset(rel, cfg["asset"])
    if not asset:
        raise Fail(f"release {clean(tag)} has no asset matching {cfg['asset']!r}", 3)
    return describe(tag, asset, cfg["private"])


def ranked_releases(api, cfg, token=None):
    """[(tag, asset)] of the 30 most recent releases with a matching asset, best first by the latest rule."""
    rule = cfg["latest"]
    cands = []
    for r in http_json(f"{api}/repos/{cfg['repo']}/releases?per_page=30", token):
        if r.get("draft") or (rule == "newest" and r.get("prerelease")):
            continue
        asset = match_asset(r, cfg["asset"])
        if not asset:
            continue
        run = re.search(r"-run(\d+)$", r["tag_name"]) if rule == "run-number" else None
        key = (int(run.group(1)) if run else -1, r.get("published_at") or "", r["tag_name"])
        cands.append((key, r["tag_name"], asset))
    cands.sort(key=lambda c: c[0], reverse=True)
    return [(tag, asset) for _, tag, asset in cands]


def latest_release(api, cfg, token=None):
    cands = ranked_releases(api, cfg, token)
    for tag, asset in cands:
        if DIGEST.fullmatch(asset.get("digest") or ""):
            log(f"  latest by rule '{cfg['latest']}': {clean(tag)} ({len(cands)} release(s) have a matching asset)")
            return describe(tag, asset, cfg["private"])
        warn(f"skipping {clean(tag)}: its asset has no SHA-256 digest")
    raise Fail(f"no release with a SHA-256-verifiable asset matching {cfg['asset']!r}", 3)


def patch_series(api, repo, app):
    """Staged patches of a series: releases <app>-<fromVC>-to-<toVC> with a digest-checked .apkpatch(.age)
    asset, as describe() dicts plus src/dst versionCodes, token and full (target size from the notes),
    newest target first. A 404 is retried with a token, in case the patch repo is private."""
    token = None
    try:
        rels = http_json(f"{api}/repos/{repo}/releases?per_page=30")
    except Fail as e:
        if " 404 " not in f" {e} ":
            raise
        token = github_token()
        rels = http_json(f"{api}/repos/{repo}/releases?per_page=30", token)
    out = []
    for r in rels:
        m = re.fullmatch(rf"{re.escape(app)}-(\d+)-to-(\d+)", r.get("tag_name", ""))
        if not m or r.get("draft"):
            continue
        asset = match_asset(r, "*.apkpatch.age") or match_asset(r, "*.apkpatch")
        if not asset:
            continue
        if not DIGEST.fullmatch(asset.get("digest") or ""):
            warn(f"skipping {clean(r['tag_name'])}: its patch has no SHA-256 digest")
            continue
        rel = describe(r["tag_name"], asset, private=token is not None)
        full = re.search(r"^target-size: (\d+)$", r.get("body") or "", re.M)
        rel.update(src=int(m.group(1)), dst=int(m.group(2)), token=token, full=int(full.group(1)) if full else None)
        out.append(rel)
    out.sort(key=lambda r: r["dst"], reverse=True)
    return out


def find_patch(api, repo, app, vc):
    """The staged patch from installed versionCode vc (newest target), or None."""
    return next((r for r in patch_series(api, repo, app) if r["src"] == vc), None)


# ---------------------------------------------------------------- cache and state

def tag_dir(appdir, tag):
    name = urllib.parse.quote(tag, safe="@+=,-._")
    if name in ("", ".", ".."):
        raise Fail(f"invalid tag {clean(tag)!r}", 2)
    return os.path.join(appdir, name)


def verify(path, size, sha):
    if os.path.getsize(path) != size:
        return False
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest() == sha


def cached_apk(appdir, tag, pattern):
    """Return release info for a verified cached APK of this tag, else None. Needs no network."""
    d = tag_dir(appdir, tag)
    try:
        names = sorted(os.listdir(d))
    except FileNotFoundError:
        return None
    for name in names:
        path = os.path.join(d, name)
        if not fnmatch.fnmatchcase(name, pattern) or name.endswith((".sha256", ".part", ".part.json")):
            continue
        try:
            with open(path + ".sha256") as f:
                sha, size = f.read().split()[:2]
            if verify(path, int(size), sha):
                return dict(tag=tag, name=name, size=int(size), sha=sha, path=path)
            warn(f"cached {path} failed verification; ignoring it")
        except (OSError, ValueError) as e:
            warn(f"cached {path} has no usable .sha256 sidecar ({e}); ignoring it")
    return None


def cached_tags(appdir):
    try:
        dirs = os.listdir(appdir)
    except FileNotFoundError:
        return []
    out = []
    for d in sorted(dirs):
        full = os.path.join(appdir, d)
        if os.path.isdir(full) and any(f.endswith(".sha256") and os.path.exists(os.path.join(full, f[:-7]))
                                       for f in os.listdir(full)):
            out.append(urllib.parse.unquote(d))
    return out


def read_json(path):
    try:
        with open(path) as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path, value):
    with open(path + ".tmp", "w") as f:
        json.dump(value, f, indent=1)
        f.write("\n")
    os.replace(path + ".tmp", path)


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Partial:
    """The .part file: always a prefix of the target APK, whichever source its bytes came from.
    .part.json records which target it belongs to and whether any byte came from the seed."""

    def __init__(self, final, rel):
        self.path, self.meta = final + ".part", final + ".part.json"
        self.rel = rel
        self.have, self.seeded, self.note = 0, False, None
        if not os.path.exists(self.path):
            return
        m = read_json(self.meta)
        size = os.path.getsize(self.path)
        if m.get("sha256") != rel["sha"] or m.get("size") != rel["size"]:
            self.note = "partial file belongs to another or unknown asset; it will be overwritten"
        elif size > rel["size"]:
            self.note = "partial file is larger than the asset; it will be overwritten"
        else:
            self.have, self.seeded = size, bool(m.get("seed"))

    def mark(self, seeded):
        self.seeded = seeded
        write_json(self.meta, {"sha256": self.rel["sha"], "size": self.rel["size"], "seed": seeded})

    def restart(self, offset=0):
        """Keep the first `offset` bytes and drop the rest."""
        if offset:
            os.truncate(self.path, offset)
        else:
            open(self.path, "wb").close()
            self.mark(False)
        self.have = offset

    def discard(self):
        for p in (self.path, self.meta):
            if os.path.exists(p):
                log(f"  removing {p}")
                os.remove(p)
        self.have, self.seeded = 0, False


class DeltaState:
    def __init__(self, appdir):
        self.path = os.path.join(appdir, "state.json")

    def failure(self):
        f = read_json(self.path).get("delta_failed")
        return f if isinstance(f, dict) else None

    def record(self, tag, reason):
        write_json(self.path, {"delta_failed": {"utc": utcnow(), "tag": tag, "reason": reason}})
        warn(f"delta failure recorded in {self.path}; later runs download in full (retry with --delta)")

    def clear(self):
        if os.path.exists(self.path):
            os.remove(self.path)
            log(f"  delta worked; removed {self.path}")


# ---------------------------------------------------------------- transfer

def assemble(part, segs, seed, remote, size):
    """Write the planned segments onto the partial file. On SeedFail, roll back to the failing segment."""
    with open(part.path, "ab") as out:
        prog = Progress(size, "assembling", part.have)

        def sink(b):
            out.write(b)
            prog.add(len(b))

        for k, s, e, c in segs:
            if k == "fetch" or e - s >= (4 << 20):
                prog.finish()
                log(f"  {k:5s} {s}-{e} ({mb(e - s)})" + (f" <- seed@{c}" if k == "copy" else ""))
            if k == "copy":
                if not part.seeded:
                    part.mark(True)
                try:
                    seed.stream(c, c + (e - s), sink)
                except SeedFail:
                    prog.finish()
                    out.flush()
                    out.truncate(s)      # bytes of a failed read are not trusted
                    raise
            else:
                remote.stream(s, e, sink)
        prog.finish()


def download(part, remote, size):
    log(f"  downloading from byte {part.have}")
    prog = Progress(size, "downloading", part.have)
    with open(part.path, "ab") as out:
        def sink(b):
            out.write(b)
            prog.add(len(b))
        try:
            remote.stream(part.have, size, sink)
        finally:
            prog.finish()


def transfer(rel, final, part, segs, seed, remote, state):
    """Produce a verified APK at `final`. segs is a delta plan, or None for a full download."""
    size = rel["size"]
    os.makedirs(os.path.dirname(final), exist_ok=True)
    resumed = part.have > 0
    if not resumed:
        part.restart()
    used_delta = bool(segs)
    recorded = False

    banner("Assemble delta" if segs else "Full resumable download")
    if resumed:
        log(f"  resuming {part.path} at {mb(part.have)}")
    if segs:
        try:
            assemble(part, trim(segs, part.have), seed, remote, size)
        except SeedFail as e:
            warn(f"reading the installed APK failed ({e}); falling back to a full download")
            state.record(rel["tag"], f"seed read failed: {e}")
            recorded, used_delta = True, False
            part.have = os.path.getsize(part.path)
            download(part, remote, size)
    else:
        download(part, remote, size)

    banner("Verify")
    complete = verify(part.path, size, rel["sha"])
    if not complete:
        warn("size or SHA-256 mismatch against the release digest")
        if part.seeded and not recorded:     # only a file holding seed bytes counts against delta
            state.record(rel["tag"], "file containing seed bytes failed SHA-256 verification")
        retry = used_delta or resumed or part.seeded
        part.discard()
        if retry:
            banner("Full download from byte 0 (fallback)")
            used_delta = False
            part.restart()
            download(part, remote, size)
            banner("Verify")
            complete = verify(part.path, size, rel["sha"])
            if not complete:
                part.discard()
    if not complete:
        raise Fail("verification failed; the bad download was removed, so a rerun starts from zero", 4)

    with open(final + ".sha256", "w") as f:
        f.write(f"{rel['sha']} {size}\n")
    worked = used_delta and part.seeded
    os.replace(part.path, final)
    if os.path.exists(part.meta):
        os.remove(part.meta)
    if worked:
        state.clear()
    log(f"  OK: {final}")
    log(f"  network used: {mb(remote.bytes)} in {remote.requests} request(s) ({'delta' if used_delta else 'full'})")
    log(f"  bandwidth : {savings(remote.bytes, size)}")


# ---------------------------------------------------------------- install and prune

TICK = 1.0          # seconds between redraws of the live counter (terminal)
QUIET_EVERY = 10.0  # seconds between plain lines when stderr is not a terminal


def clock(seconds):
    m, s = divmod(int(seconds), 60)
    return f"{m}:{s:02d}"


def run_with_counter(cmd):
    """Run adb install and show that it is alive: adb prints nothing between its first line and 'Success'
    (the wait is Android verifying the signature and optimizing dex code after the last byte is sent).
    Terminal: one line redrawn every TICK seconds. Otherwise: a plain line every QUIET_EVERY seconds.
    adb's own output (small) is held and printed afterwards so it never tangles with the counter."""
    tty = sys.stderr.isatty()
    start = time.monotonic()
    shown = 0.0
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        while True:
            try:
                out, _ = p.communicate(timeout=TICK if tty else min(TICK, QUIET_EVERY))
                break
            except subprocess.TimeoutExpired:
                now = time.monotonic() - start
                if tty:
                    print(f"\r\033[K  installing... {clock(now)} elapsed (adb still running)", end="", file=sys.stderr, flush=True)
                elif now - shown >= QUIET_EVERY:
                    shown = now
                    log(f"  installing... {clock(now)} elapsed (adb still running)")
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait()
    if tty:
        print("\r\033[K", end="", file=sys.stderr, flush=True)
    for line in out.decode(errors="replace").splitlines():
        log(f"  {clean(line)}")
    log(f"  adb install finished in {clock(time.monotonic() - start)} (exit {p.returncode})")
    return p.returncode


def install(a, pkg, apk):
    banner("Install")
    try:
        adb = Adb(a.serial)
    except SeedFail as e:
        raise Fail(f"{e}; APK kept at {apk}", 1)
    cmd = adb.base() + ["install", "-r", apk]
    log(f"  running: {shlex.join(cmd)}")
    rc = run_with_counter(cmd)
    if rc != 0:
        raise Fail(f"adb install failed (exit {rc}); APK kept at {apk}", 1)
    banner("Installed package")
    try:
        log(adb.text(f"pm path {pkg}"))
        log(adb.text(f"dumpsys package {pkg} | grep -E 'versionName|primaryCpuAbi|lastUpdateTime'"))
    except SeedFail as e:
        warn(f"installed, but reading package details failed: {e}")


CACHE_SUFFIXES = (".apk", ".apk.sha256", ".part", ".part.json", ".sha256")


def prune(appdir, current):
    """Offer to delete cached APKs (and leftover partials) older than the one just installed."""
    keep = os.path.dirname(current)
    cutoff = os.path.getmtime(current)
    old = []
    for d in sorted(os.listdir(appdir)):
        full = os.path.join(appdir, d)
        if full == keep or not os.path.isdir(full) or os.path.islink(full):
            continue
        files = [os.path.join(full, f) for f in sorted(os.listdir(full))]
        files = [f for f in files if os.path.isfile(f) and f.endswith(CACHE_SUFFIXES)]
        if files and max(map(os.path.getmtime, files)) < cutoff:
            old.append((full, files))
    if not old:
        log("\n  no older cached APKs to prune")
        return
    banner("Older cached files")
    total = 0
    for _, files in old:
        for f in files:
            total += os.path.getsize(f)
            log(f"  {mb(os.path.getsize(f)):>10}  {f}")
    if not confirm(f"Delete these older cached files ({mb(total)})?"):
        log("  kept")
        return
    for d, files in old:
        for f in files:
            os.remove(f)
            log(f"  removed {f}")
        if not os.listdir(d):
            os.rmdir(d)
            log(f"  removed directory {d}")


# ---------------------------------------------------------------- delta or full

def decide(a, rel, remote, adb, seed_path, part, state, rates, ctx, need_zip=False):
    """Delta plan or full download for rel: (segs or None, why it is full, parsed release zip or None).
    need_zip parses the release zip even for a full download (first install: certificate). The seed,
    once opened, is kept in ctx["seed"] so its timings are learned. Logs the link, coalesce and verdict."""
    size = rel["size"]
    segs = why = new = None
    failed = state.failure()
    if a.full:
        why = "--full"
    elif not seed_path:
        why = "no installed APK to use as seed"
    elif failed and not a.delta:
        why = (f"a delta failed for this app on {clean(failed.get('utc'))} "
               f"({clean(failed.get('reason'))}); --delta retries")
    if not why or need_zip:
        try:
            new = parse_zip(remote, size)
        except Fail as e:
            if e.code == 3:          # network trouble: stop, do not offer a full download instead
                raise
            warn(f"cannot read the release APK's structure: {e}")
            why = why or str(e)
    if not why:
        try:
            seed = ctx["seed"] = Seed(seed_path, adb)
            segs = plan(new[0], parse_zip(seed, seed.size)[0], size)
            if not any(k == "copy" for k, *_ in segs):
                segs, why = None, "nothing reusable in the installed APK"
        except SeedFail as e:
            segs, why = None, str(e)
        except Fail as e:
            if e.code == 3:
                raise
            segs, why = None, str(e)
    if segs:
        seed = ctx.get("seed")
        r = rates.current(remote, seed)[0]
        log(f"  link      : {rates.describe(remote, seed)}")
        merged, n, nbytes = coalesce(segs, r)
        if any(k == "copy" for k, *_ in merged):
            segs = merged
            if n:
                log(f"  coalesce  : {n} seed cop{'y' if n == 1 else 'ies'} ({mb(nbytes)}) fetched instead, "
                    f"saving adb calls and range requests")
        worth, reason = verdict(trim(segs, part.have), r)
        if segs is not merged:
            worth, reason = False, "downloading every seed copy costs less than reading it over adb"
        if worth:
            log(f"  verdict   : delta {reason}")
        elif a.delta:
            log(f"  verdict   : full download would be cheaper ({reason}); --delta forces the delta")
        else:
            segs, why = None, f"delta not worth it: {reason}; --delta forces it"
    return segs, why, new


# ---------------------------------------------------------------- check (no prompts)

UPDATES = ("update", "differs")         # statuses that count as an update (exit 100)
STATUS_TEXT = {
    "current": "up to date",
    "update": "update available",
    "differs": "update available (installed build is not one of the recent releases)",
    "absent": "not installed",
    "unknown": "unknown",
    "error": "check failed",
}


def installed_info(adb, pkg):
    """dict(path, size, name, code) of the installed base.apk, or None if the package is not installed."""
    path = adb.installed_apk(pkg)
    if not path:
        return None
    name, code = adb.version(pkg)
    size = Seed(path, adb).size
    return dict(path=path, size=size, name=name, code=code)


def installed_sha(adb, inst):
    """SHA-256 of the installed base.apk: on the device, else streamed over adb (one read of the file)."""
    if "sha" not in inst:
        sha = adb.sha256(inst["path"])
        if not sha:
            h, seed = hashlib.sha256(), Seed(inst["path"], adb)
            prog = Progress(seed.size, "hash base.apk")
            seed.stream(0, seed.size, lambda b: (h.update(b), prog.add(len(b))))
            prog.finish()
            sha = h.hexdigest()
        inst["sha"] = sha
        log(f"  installed sha256 {sha}")
    return inst["sha"]


def show_installed(inst):
    v = f"{inst['name'] or '?'} (versionCode {inst['code'] if inst['code'] is not None else '?'})"
    log(f"  installed : {v}, base.apk {mb(inst['size'])}")
    return v


def check_release(a, name, cfg, adb, rates):
    row = dict(app=name, status="unknown", installed="", latest="", transfer="")
    pkg = cfg["package"]
    appdir = os.path.join(os.path.abspath(a.dir), name)
    token = github_token() if cfg["private"] else None
    log(f"  {cfg['repo']}  asset {cfg['asset']}  package {pkg}")

    inst = None
    if adb:
        inst = installed_info(adb, pkg)
        if inst:
            row["installed"] = show_installed(inst)
        else:
            log(f"  installed : no ({pkg} is not installed)")
            row["status"], row["installed"] = "absent", "-"

    ranked = ranked_releases(a.api, cfg, token)
    good = []
    for tag, asset in ranked:
        if DIGEST.fullmatch(asset.get("digest") or ""):
            good.append(describe(tag, asset, cfg["private"]))
        elif not good:
            warn(f"skipping {clean(tag)}: its asset has no SHA-256 digest")
    if not good:
        raise Fail(f"no release with a SHA-256-verifiable asset matching {cfg['asset']!r}", 3)
    rel = good[0]
    row["latest"] = clean(rel["tag"])
    log(f"  latest    : {clean(rel['tag'])} by rule '{cfg['latest']}': {clean(rel['name'])}, {mb(rel['size'])}")

    if inst:
        same = [r for r in good if r["size"] == inst["size"]]
        hit = next((r for r in same if r["sha"] == installed_sha(adb, inst)), None) if same else None
        if hit is rel:
            row["status"], row["installed"] = "current", clean(rel["tag"])
        elif hit:
            row["status"], row["installed"] = "update", clean(hit["tag"])
            behind = good.index(hit)
            log(f"  installed = release {clean(hit['tag'])} ({behind} release{'s' if behind != 1 else ''} behind)")
        else:
            row["status"] = "differs"
            log(f"  installed base.apk matches none of the {len(good)} recent release(s) by size and SHA-256")
    log(f"  status    : {STATUS_TEXT[row['status']]}")
    if row["status"] == "current":
        return row

    cached = cached_apk(appdir, rel["tag"], cfg["asset"])
    if cached and cached["sha"] == rel["sha"]:
        row["transfer"] = "cached: install needs no download"
        log(f"  transfer  : {row['transfer']} ({cached['path']})")
        log(f"  run       : apkdelta {name} {clean(rel['tag'])}")
        return row
    final = os.path.join(tag_dir(appdir, rel["tag"]), rel["name"])
    part, remote, ctx = Partial(final, rel), Remote(rel["url"], token), {}
    try:
        segs, why, _ = decide(a, rel, remote, adb, inst and inst["path"], part, DeltaState(appdir), rates, ctx)
    finally:
        rates.learn(remote, ctx.get("seed"))
    left = rel["size"] - part.have
    if segs:
        todo = trim(segs, part.have)
        fetch = sum(e - s for k, s, e, _ in todo if k == "fetch")
        nreq = sum(k == "fetch" for k, *_ in todo)
        row["transfer"] = f"delta {mb(fetch)} of {mb(rel['size'])}"
        log(f"  transfer  : delta, {mb(fetch)} in {nreq} range request(s), {mb(left - fetch)} from the installed APK")
    else:
        fetch = left
        row["transfer"] = f"full {mb(fetch)}"
        log(f"  transfer  : full download of {mb(fetch)} ({why})")
    if part.have:
        log(f"  resume    : {mb(part.have)} already in {part.path}")
    log(f"  bandwidth : {savings(fetch, rel['size'])}")
    log(f"  run       : apkdelta {name}")
    return row


def check_patch(a, name, cfg, adb, rates):
    row = dict(app=name, status="unknown", installed="", latest="", transfer="")
    pkg, repo = cfg["package"], cfg["patches"]
    log(f"  patches from {repo}  package {pkg}")
    vc = None
    if adb:
        inst = installed_info(adb, pkg)
        if not inst:
            log(f"  installed : no ({pkg} is not installed)")
            row["status"], row["installed"] = "absent", "-"
            log(f"  status    : {STATUS_TEXT['absent']}; install the build to anchor by hand (apkpatch --set-anchor)")
            return row
        show_installed(inst)
        vc = inst["code"]
        if vc is None:
            raise Fail(f"could not read the versionCode of {pkg}", 2)
        row["installed"] = str(vc)
    series = patch_series(a.api, repo, name)
    if series:
        row["latest"] = str(series[0]["dst"])
        log(f"  staged    : " + ", ".join(clean(r["tag"]) for r in series))
    else:
        log(f"  staged    : none on {repo}")
    staged = next((r for r in series if r["src"] == vc), None) if vc is not None else None
    if staged:
        row["status"], row["latest"] = "update", str(staged["dst"])
        log(f"  status    : {STATUS_TEXT['update']}: versionCode {vc} -> {staged['dst']}")
        row["transfer"] = f"patch {mb(staged['size'])}" + (f" of {mb(staged['full'])}" if staged["full"] else "")
        log(f"  transfer  : patch {mb(staged['size'])} ({clean(staged['name'])}), then a rebuild on the device")
        if staged["full"]:
            log(f"  bandwidth : {savings(staged['size'], staged['full'])}")
            worth, reason = patch_verdict(staged["size"], staged["full"], rates.current()[0])
            log(f"  verdict   : {'patch' if worth else 'a full download looks cheaper:'} {reason}")
            if not worth:
                row["transfer"] += " (full looks cheaper)"
        log(f"  run       : apkpatch --repo {repo} --app {name}")
    elif vc is None:
        log("  status    : unknown (no adb device to read the installed versionCode)")
    elif any(r["dst"] == vc for r in series):
        row["status"] = "current"
        log(f"  status    : {STATUS_TEXT['current']} (the staged patch's target is installed)")
    elif series:
        row["note"] = f"staged patch starts at {series[0]['src']}"
        log(f"  status    : unknown: the staged patch starts at versionCode {series[0]['src']}, not the installed "
            f"{vc}; after a manual update, anchor it with apkpatch --set-anchor URL")
    else:
        log("  status    : unknown: nothing staged (up to date, or the workflow has not run)")
    return row


def check(a, rates):
    """Report installed vs latest for each app, with what an update would download. No prompts, no
    downloads beyond planning. Exit: the first error's code if any check failed, else 100 if any app has
    an update, else 0. stdout: the names of apps with an update, one per line."""
    names = a.names or list_apps(a.apps)
    if not names:
        log(f"no configured apps in {a.apps}")
        return 2
    banner("Device")
    try:
        adb = Adb(a.serial)
    except SeedFail as e:
        adb = None
        warn(f"installed state unknown: {e}")
    rows = []
    for name in names:
        banner(f"Check {clean(name)}")
        try:
            cfg = load_config(a.apps, name)
            rows.append((check_patch if cfg["kind"] == "patch" else check_release)(a, name, cfg, adb, rates))
        except Fail as e:
            log(colored(f"  error: {e}", "31"))
            rows.append(dict(app=name, status="error", installed="", latest="", transfer=str(e), code=e.code))
    banner(f"Summary {utcnow()}")
    w = max(len(r["app"]) for r in rows)
    for r in rows:
        ver = f"{r['installed']} -> {r['latest']}" if r["status"] in UPDATES else (r["installed"] or r["latest"])
        extra = r["transfer"] or r.get("note", "")
        line = f"  {clean(r['app']):<{w}}  {r['status']:<8} {clean(ver):<34} {clean(extra)}".rstrip()
        log(colored(line, {"current": "32", "error": "31"}.get(r["status"], "33" if r["status"] in UPDATES else "0")))
    for r in rows:
        if r["status"] in UPDATES:
            print(r["app"])
    errors = [r for r in rows if r["status"] == "error"]
    if errors:
        log(colored(f"\n  {len(errors)} check(s) failed; exit {errors[0]['code']}", "31"))
        return errors[0]["code"]
    return 100 if any(r["status"] in UPDATES for r in rows) else 0


# ---------------------------------------------------------------- main flow

def parse_args(argv):
    here = os.path.dirname(os.path.realpath(__file__))
    ap = argparse.ArgumentParser(prog="apkdelta", description="Delta-install an APK from a GitHub release.")
    ap.add_argument("names", nargs="*", metavar="app [tag]",
                    help="app name (apps/<app>.toml) and optional release tag (default: latest, which needs the "
                         "network); with --check, any number of app names (default: all configured apps)")
    ap.add_argument("--check", action="store_true",
                    help="report installed vs latest and what an update would download; no prompts; "
                         "exit 100 if an update is available")
    ap.add_argument("--dry-run", action="store_true", help="show the transfer plan and stop")
    how = ap.add_mutually_exclusive_group()
    how.add_argument("--full", action="store_true", help="full download, no delta")
    how.add_argument("--delta", action="store_true", help="use a delta even when the cost model prefers a full download, or after a recorded failure")
    ap.add_argument("--no-install", action="store_true", help="download and verify only")
    ap.add_argument("--serial", help="adb serial (default: ANDROID_SERIAL, the loopback device, or the only one)")
    ap.add_argument("--dir", default=os.environ.get("APKDELTA_APKS") or os.path.expanduser("~/dev/apkdelta/apks"),
                    help="cache root (default: %(default)s)")
    ap.add_argument("--apps", default=os.environ.get("APKDELTA_APPS") or os.path.join(here, "apps"),
                    help="config directory (default: %(default)s)")
    ap.add_argument("--api", default=os.environ.get("APKDELTA_API") or "https://api.github.com", help=argparse.SUPPRESS)
    ap.add_argument("--version", action="version", version=f"apkdelta {APP_VERSION} ({REVISION_DATE})")
    a = ap.parse_args(argv)
    if not a.check and len(a.names) > 2:
        ap.error("give one app and at most one tag (several apps only with --check)")
    a.app = None if a.check else (a.names[0] if a.names else None)
    a.tag = None if a.check else (a.names[1] if len(a.names) > 1 else None)
    return a


def run(argv=None):
    a = parse_args(argv)
    rates, ctx = Rates(a.dir), {}
    try:
        return flow(a, rates, ctx)
    finally:
        rates.learn(ctx.get("remote"), ctx.get("seed"))


def flow(a, rates, ctx):
    log(colored(f"apkdelta {APP_VERSION} ({REVISION_DATE})  started {utcnow()}", "1"))
    if a.check:
        return check(a, rates)
    if not a.app:
        log(f"usage: apkdelta <app> [tag] [--dry-run] [--full|--delta] [--no-install] [--serial S]\n"
            f"       apkdelta --check [app ...]\n"
            f"configured apps in {a.apps}: {', '.join(list_apps(a.apps)) or 'none'}")
        return 2
    cfg = load_config(a.apps, a.app)
    if cfg["kind"] == "patch":
        raise Fail(f"{a.app} is updated by binary patches: apkpatch --repo {cfg['patches']} --app {a.app}", 2)
    pkg = cfg["package"]
    appdir = os.path.join(os.path.abspath(a.dir), a.app)
    log(f"  app {a.app}: {cfg['repo']}  asset {cfg['asset']}  package {pkg}")
    log(f"  cache {appdir}")

    tok = []

    def token():
        """The GitHub token for a private repo, looked up once and only when the network is used."""
        if cfg["private"] and not tok:
            tok.append(github_token())
        return tok[0] if tok else None

    # ---- release: cache first, network only when needed
    banner("Release")
    cached = rel = None
    if a.tag:
        cached = cached_apk(appdir, a.tag, cfg["asset"])
        if cached:
            log(f"  cached and verified: {cached['path']}; no network needed")
        else:
            log(f"  no verified cache for {clean(a.tag)}; asking GitHub")
            rel = release_by_tag(a.api, cfg, a.tag, token())
    else:
        try:
            rel = latest_release(a.api, cfg, token())
        except Fail as e:
            tags = cached_tags(appdir)
            if tags:
                log(f"  cached tags installable offline (apkdelta {a.app} TAG): {clean(', '.join(tags))}")
            raise e
        cached = cached_apk(appdir, rel["tag"], cfg["asset"])
        if cached and cached["sha"] != rel["sha"]:
            warn("cached APK differs from the published asset (re-uploaded?); downloading again")
            cached = None
        elif cached:
            log(f"  already cached and verified: {cached['path']}")
    info = cached or rel
    log(f"  {clean(info['tag'])}: {clean(info['name'])}, {info['size']} bytes ({mb(info['size'])}), sha256 {info['sha']}")

    if cached and a.no_install:
        log("  APK ready (not installed)")
        print(cached["path"])
        return 0

    # ---- device
    banner("Device")
    adb = seed_path = None
    state_known = False
    try:
        adb = Adb(a.serial)
        seed_path = adb.installed_apk(pkg)
        state_known = True
        log(f"  installed: {seed_path}" if seed_path else f"  {pkg} is not installed (first install)")
    except SeedFail as e:
        warn(f"installed state unknown: {e}")
    first = not (state_known and seed_path)

    # ---- plan
    banner("Transfer plan")
    final = cached["path"] if cached else os.path.join(tag_dir(appdir, rel["tag"]), rel["name"])
    segs = seed = remote = part = None
    certs = {}
    if cached:
        log("  download: nothing (cached)")
        if first:
            src = LocalFile(final)
            try:
                certs = signer_certs(src, *parse_zip(src, src.size))
            except Fail as e:
                warn(f"cannot read the APK structure: {e}")
    else:
        size = rel["size"]
        remote = ctx["remote"] = Remote(rel["url"], token())
        state = DeltaState(appdir)
        part = Partial(final, rel)
        if part.note:
            warn(part.note)
        probe = appdir
        while not os.path.exists(probe):
            probe = os.path.dirname(probe)
        free = shutil.disk_usage(probe).free
        need = size - part.have + MARGIN
        log(f"  free space {mb(free)}; need up to {mb(need)} "
            f"({'below 1 GiB' if need < GIB else f'{need / GIB:.1f} GiB'})")
        if free < need:
            raise Fail(f"not enough free space for {appdir}", 2)

        segs, why, new = decide(a, rel, remote, adb, seed_path, part, state, rates, ctx, need_zip=first)
        seed = ctx.get("seed")
        if first and new:
            certs = signer_certs(remote, *new)
        if part.have:
            log(f"  resume    : {mb(part.have)} already in {part.path}")
        left = size - part.have
        if segs:
            todo = trim(segs, part.have)
            copy = sum(e - s for k, s, e, _ in todo if k == "copy")
            fetch = left - copy
            log("  mode      : delta")
            log(f"  from seed : {mb(copy)} in {sum(k == 'copy' for k, *_ in todo)} segment(s)")
            log(f"  download  : {mb(fetch)} in {sum(k == 'fetch' for k, *_ in todo)} range request(s)")
            log(f"  bandwidth : {savings(fetch, size)}")
            log(f"  fallback  : full download of up to {mb(size)} if the delta fails")
        else:
            fetch = left
            log(f"  mode      : full download ({why})")
            log(f"  download  : {mb(fetch)} of {mb(size)}")
            if part.have:
                log(f"  fallback  : full download of {mb(size)} if the resumed file fails verification")
        log(f"  planning used {mb(remote.bytes)} of network in {remote.requests} request(s)")
        log(f"  save to   : {final}")
    if not a.no_install:
        log(f"  install   : adb -s {adb.serial} install -r" if adb else
            "  install   : no usable adb device right now; it is looked for again after the download")

    if first:
        show_certs(certs)
        if not certs and not a.no_install:
            raise Fail("not installing: first install (or unknown state) without a readable signing certificate", 4)

    if a.dry_run:
        log("\n  --dry-run: stopping; nothing was written")
        return 0

    # ---- one confirmation for download and install
    what = f"{a.app} {clean(info['tag'])}"
    if cached:
        question = f"Install cached {what} ({mb(info['size'])}) over {pkg}?"
    elif a.no_install:
        question = f"Download {what} ({mb(fetch)} to fetch), without installing?"
    else:
        question = f"Download {what} ({mb(fetch)} to fetch) and install it as {pkg}?"
    if not confirm(question):
        log("  cancelled; nothing changed")
        return 0

    if not cached:
        transfer(rel, final, part, segs, seed, remote, state)
        if first and certs:
            src = LocalFile(final)
            if set(signer_certs(src, *parse_zip(src, src.size))) != set(certs):
                raise Fail(f"signing certificate in the downloaded APK differs from the one shown; "
                           f"not installing {final}", 4)
    if a.no_install:
        log("  APK ready (not installed)")
        print(final)
        return 0

    install(a, pkg, final)
    prune(appdir, final)
    print(final)
    return 0


def main(argv=None):
    try:
        return run(argv)
    except Fail as e:
        log(colored(f"\nERROR: {e}", "31"))
        return e.code
    except KeyboardInterrupt:
        log("\n\ninterrupted; any partial download is kept and a rerun resumes it")
        return 130
    except (OSError, ValueError) as e:
        log(colored(f"\nERROR: {type(e).__name__}: {e}", "31"))
        return 3


if __name__ == "__main__":
    sys.exit(main())
