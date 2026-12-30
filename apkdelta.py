#!/usr/bin/env python3
"""apkdelta - what apd's verbs share (koedx/apkdelta): config, GitHub releases, adb, rates and the worth-it
gate, cache, resumable downloads, install. The command line is apd.py, the patch engine apkpatch.py.

Every APK is verified against the release asset's SHA-256 digest before it is installed. Design:
docs/design.md. Logs go to stderr.
"""
import datetime, fnmatch, hashlib, http.client, json, os, re, shlex, shutil, struct
import collections, email.utils, random, socket, subprocess, sys, threading, time, zlib
import urllib.error, urllib.parse, urllib.request

try:
    import tomllib
except ImportError:  # pragma: no cover
    sys.exit("apkdelta needs Python 3.11 or newer (tomllib)")

APP_VERSION = "0.15.0"
REVISION_DATE = "2026-12-30 UTC"

LINK_WEIGHT = 2.0           # a second of downloading counts this much: the link is shared, others wait too
MIN_SAVED = 1_000_000       # a patch must save at least this many bytes
RATE_DEFAULTS = {           # used until measured; slow-link guesses, so an unknown link leans to a patch
    "bw_Bps": 200e3,        # download speed
    "rebuild_Bps": 5e6,     # staged patch: target bytes rebuilt per second (zstd, recompression)
    "patch_Bps": 5e6,       # release patch: target bytes rebuilt per second (bspatch.py; a guess until measured)
}
EWMA = 0.25                 # weight of a new measurement in the stored average
RATES_FORMAT = 3            # 3: rebuild_Bps measured with base.apk read directly
CHUNK = 1 << 20
NET_CHUNK = 16 << 10   # network reads: small, so progress moves smoothly even on a slow link
SEED_BS = 65536             # dd block size for seed reads; skip= seeks, so a read costs the same at any offset
MARGIN = 64 * 1024 * 1024   # free-space margin on top of the bytes still to be written
GIB = 1 << 30
AGENT = f"apd/{APP_VERSION}"
LOOPBACK = ("localhost:5555", "127.0.0.1:5555", "emulator-5554")   # one device: the tablet itself
ADB_WAIT = 120.0            # seconds to wait for the user to bring adb back
ADB_POLL = 2.0              # seconds between looks at adb while waiting
SYSTEM_BIN = "/system/bin"  # Android's own tools
NET_TRIES = 6               # failures in a row, without a new byte, before the server is given up
NET_WAIT = 2.0              # seconds before the first retry; doubles each time
OFFLINE_WAIT = 600.0        # seconds to wait for this device's own network
OFFLINE_POLL = 2.0          # seconds between looks at it
LONGEST_WAIT = 120.0        # a server that asks for a longer pause ends the run
NET_ERRORS = (urllib.error.URLError, http.client.HTTPException, OSError)


# Terminal output is shared with a progress ticker thread: both write under _OUT, and a message
# logged while a progress line is open first ends that line (the ticker redraws it below).
_OUT = threading.RLock()
_line_open = False


def log(msg=""):
    global _line_open
    with _OUT:
        if _line_open:
            sys.stderr.write("\n")
            _line_open = False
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


class NoDevice(SeedFail):
    """No usable adb device. cause: debugging, unresponsive, rebooted, unauthorized, offline or unknown; adb is the
    client that looked, which can wait for the device to come back."""

    def __init__(self, msg, cause, adb):
        super().__init__(msg)
        self.cause, self.adb = cause, adb


class Progress:
    """Visible progress: bar, percent, bytes, speed, ETA. On a terminal a ticker thread redraws the
    line every TICK seconds, also while no bytes arrive (a stall shows as falling speed); elsewhere a
    line per 10%. Speed is measured over the last WINDOW seconds, so the ETA counts down smoothly."""
    TICK, WINDOW = 1.0, 10.0

    def __init__(self, total, label, start=0, tty=None, clock=time.monotonic):
        self.total, self.label, self.done = total, label, start
        self.clock = clock
        self.samples = collections.deque([(clock(), start)])
        self.tty = sys.stderr.isatty() if tty is None else tty
        self.step = -1
        self.stop = None        # threading.Event while the ticker runs

    def add(self, n):
        self.done += n
        if not self.tty:
            self._show()
        elif self.done >= self.total:
            self._show()        # the final 100% line at once, not up to a tick later
        elif self.stop is None:
            self._show()
            self.stop = threading.Event()
            threading.Thread(target=self._tick, args=(self.stop,), daemon=True).start()

    def _tick(self, stop):
        while not stop.wait(self.TICK):
            self._show(stop)

    def speed(self, now):
        """Bytes per second over the last WINDOW seconds (since the start, until WINDOW has passed)."""
        self.samples.append((now, self.done))
        while len(self.samples) > 2 and now - self.samples[1][0] >= self.WINDOW:
            self.samples.popleft()
        t, d = self.samples[0]
        return (self.done - d) / (now - t) if now > t else 0.0

    def line(self, now):
        pct = 100.0 * self.done / self.total if self.total else 100.0
        bps = self.speed(now)
        left = max(self.total - self.done, 0)
        if not left:
            eta = "ETA 0m00s"
        elif bps > 0:
            e = int(left / bps + 0.5)
            eta = f"ETA {e // 60}m{e % 60:02d}s"
        else:
            eta = "ETA --m--s (stalled)"
        return (f"  {self.label} [{'#' * int(pct // 5):<20}] {pct:5.1f}%  "
                f"{self.done / 1e6:.1f}/{mb(self.total)}  {bps / 1e6:.2f} MB/s  {eta}")

    def _show(self, ticker=None):
        global _line_open
        with _OUT:
            if ticker is not None and ticker.is_set():
                return          # finish() ran meanwhile: don't redraw a closed line
            text = self.line(self.clock())
            if self.tty:
                sys.stderr.write("\r" + text + "\x1b[K")
                sys.stderr.flush()
                _line_open = True
            else:
                pct = 100.0 * self.done / self.total if self.total else 100.0
                if int(pct // 10) != self.step:
                    self.step = int(pct // 10)
                    log(text)

    def finish(self):
        """Stop the ticker and end the progress line, so that the next message starts on its own line."""
        global _line_open
        if self.stop is not None:
            self.stop.set()
            self.stop = None
        with _OUT:
            if _line_open:
                sys.stderr.write("\n")
                sys.stderr.flush()
                _line_open = False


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


def online():
    """Whether this device has a route to the internet. Connecting a UDP socket sends nothing: it only looks up
    the route, and fails at once without one. Asked only after a request has failed. A VPN app that keeps its
    route up while the link below it is gone looks online; then the retries' limit applies."""
    for family, address in ((socket.AF_INET, "1.1.1.1"), (socket.AF_INET6, "2606:4700:4700::1111")):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as s:
                s.connect((address, 53))
            return True
        except OSError:
            pass
    return False


def pause(seconds, text, until=None, poll=1.0):
    """Wait, counting down in place on a terminal (one plain line elsewhere), or until until() is true."""
    tty = sys.stderr.isatty()
    if not tty:
        log(f"  {text}, up to {seconds:.0f} s" if until else f"  {text} in {seconds:.0f} s")
    left = seconds
    try:
        while left > 0:
            if tty:
                sys.stderr.write(f"\r  {text}: {left:.0f} s \x1b[K")
                sys.stderr.flush()
            time.sleep(min(poll, left))
            left -= poll
            if until and until():
                return True
        return False
    finally:
        if tty:
            sys.stderr.write("\r\x1b[K")
            sys.stderr.flush()


def asked_wait(headers):
    """Seconds the server asks to wait: Retry-After (seconds or a date), else GitHub's rate-limit reset. None: neither."""
    after = headers.get("Retry-After") or ""
    if after.strip().isdigit():
        return float(after)
    try:
        return max(email.utils.parsedate_to_datetime(after).timestamp() - time.time(), 0.0)
    except (TypeError, ValueError):
        pass
    if headers.get("X-RateLimit-Remaining") == "0" and (headers.get("X-RateLimit-Reset") or "").isdigit():
        return max(int(headers["X-RateLimit-Reset"]) - time.time(), 0.0)
    return None


class Patience:
    """Decides what follows a failed request, by what failed:
    - this device is offline: wait for its network; no try is used up;
    - the server or the way to it (timeout, refused, 5xx, 408, 429, a rate limit): try again after a growing wait,
      NET_TRIES failures in a row at most;
    - a permanent answer (401, 404, other 4xx): stop at once.
    failed() returns when it is time to try again, else raises Fail (exit code 3)."""

    def __init__(self, what, hints=None):
        self.what, self.hints, self.tries = what, hints or {}, 0

    def failed(self, e, moved=False):
        """moved: new bytes arrived since the last failure, so the count starts again."""
        if moved:
            self.tries = 0
        wait = None
        if isinstance(e, urllib.error.HTTPError):
            wait = asked_wait(e.headers)
            if not (e.code >= 500 or e.code in (408, 429) or (e.code == 403 and wait is not None)):
                raise Fail(f"{self.what}: the server answered {e.code}{self.hints.get(e.code, '')}")
            if wait is not None and wait > LONGEST_WAIT:
                at = datetime.datetime.fromtimestamp(time.time() + wait, datetime.timezone.utc)
                raise Fail(f"{self.what}: the server answered {e.code} and asks to wait until {at:%Y-%m-%dT%H:%MZ}")
        elif not online():
            log()
            warn(f"{self.what}: this device is offline ({clean(e)})")
            if not pause(OFFLINE_WAIT, "waiting for the network", online, OFFLINE_POLL):
                raise Fail(f"{self.what}: still offline after {OFFLINE_WAIT / 60:.0f} minutes; a rerun goes on from here")
            log("  the network is back")
            return
        self.tries += 1
        if self.tries >= NET_TRIES:
            raise Fail(f"{self.what}: no success in {NET_TRIES} tries: {clean(e)}")
        wait = max(NET_WAIT * 2 ** (self.tries - 1) * random.uniform(0.75, 1.25), wait or 0.0)
        log()
        warn(f"{self.what}: {clean(e)}")
        pause(wait, f"retry {self.tries} of {NET_TRIES - 1}")


def http_json(url, token=None):
    patience = Patience(f"GitHub API {url}", {
        401: " (the GitHub token was rejected; renew it)",
        404: " (no such repo or release" + (", or the token can't read this repo)" if token else
                                            "; for a private repo set private = true in its config)"),
        403: " (refused)"})
    while True:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=api_headers(token)), timeout=30) as r:
                return json.load(r)
        except (*NET_ERRORS, ValueError) as e:
            patience.failed(e)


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
    """Single-range reader. Resolves the asset's signed URL, again after each failure, and goes on from the last
    byte; Patience decides whether and when."""

    def __init__(self, page_url, token=None):
        self.page_url = page_url
        self.token = token
        self.url = None
        self.requests = 0
        self.bytes = 0
        self.body = []          # (bytes, seconds) of each completed response body

    def stream(self, start, end, sink):
        """Fetch bytes [start, end) with ONE Range header, calling sink(bytes). Resumes on error."""
        pos = start
        patience = Patience("download", {404: " (the file is gone from the release)"})
        fresh = False                               # self.url was signed for this very try
        while pos < end:
            before = pos
            try:
                fresh = self.url is None
                if fresh:
                    log("  resolving release URL ...")
                    self.url = resolve(self.page_url, self.token)
                    if self.token and self.url == self.page_url:
                        raise Fail("GitHub served the private asset without a redirect; not supported", 3)
                req = urllib.request.Request(self.url, headers={
                    "Range": f"bytes={pos}-{end - 1}", "User-Agent": AGENT})
                self.requests += 1
                with urllib.request.urlopen(req, timeout=60) as r:
                    t1 = time.monotonic()
                    first = pos
                    if r.status != 206:
                        raise Fail(f"expected 206, got {r.status} (server ignored Range)")
                    cr = r.headers.get("Content-Range", "")
                    if not cr.startswith(f"bytes {pos}-"):
                        raise Fail(f"unexpected Content-Range '{cr}' for start {pos}")
                    while pos < end:
                        try:
                            b = r.read(min(NET_CHUNK, end - pos))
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
                self.url = None
                if isinstance(e, urllib.error.HTTPError) and e.code == 403 and not fresh:
                    log("  the signed URL has expired")
                    continue
                patience.failed(e, moved=pos > before)
                log(f"  going on from byte {pos}")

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
        self.want = serial or os.environ.get("ANDROID_SERIAL")
        self.states, self.answer = {}, ""       # last `adb devices` and last answer of `adb connect`
        self.serial = self._find(log)
        if not self.serial:
            raise self._no_device()
        log(f"  adb device: {self.serial}")

    def _run(self, args):
        return subprocess.run([self.exe, *args], stdin=subprocess.DEVNULL, capture_output=True)

    def _look(self):
        """Read every device's state (device, unauthorized, offline, ...); return the one to use, or None."""
        out = self._run(["devices"]).stdout.decode(errors="replace")
        rows = [line.split() for line in out.splitlines() if not line.startswith(("*", "List of"))]
        self.states = {r[0]: r[1] for r in rows if len(r) >= 2}
        devs = [name for name, state in self.states.items() if state == "device"]
        if self.want in devs:
            return self.want
        if self.want and self.want not in LOOPBACK:
            raise SeedFail(f"adb device {self.want} is {self.states.get(self.want, 'not connected')}"
                           f" (online: {', '.join(devs) or 'none'})")
        for name in LOOPBACK:
            if name in devs:
                return name
        if self.want or not devs:
            return None
        if len(devs) == 1:
            return devs[0]
        raise SeedFail(f"several adb devices online {devs}; pass --serial or set ANDROID_SERIAL")

    def _loopback_state(self):
        return next((self.states[name] for name in LOOPBACK if name in self.states), None)

    def _find(self, say):
        """The serial to use. Without one online, reset a stuck connection and connect to the loopback
        port once. An unauthorized connection is left alone: its question is on the screen."""
        serial = self._look()
        if serial or self._loopback_state() in ("unauthorized", "authorizing"):
            return serial
        if self._loopback_state() == "offline":
            say("  adb device is offline; trying: adb disconnect localhost:5555; adb reconnect offline")
            self._run(["disconnect", "localhost:5555"])
            self._run(["reconnect", "offline"])
        say("  no online adb device; trying: adb connect localhost:5555")
        p = self._run(["connect", "localhost:5555"])
        lines = (p.stdout + b"\n" + p.stderr).decode(errors="replace").splitlines()
        self.answer = clean(" ".join(l.strip() for l in lines if l.strip() and not l.startswith("*")))
        say(f"  adb answered: {self.answer or 'nothing'}")
        return self._look()

    def _no_device(self):
        """Why there is no device, as a NoDevice whose message says what to do."""
        state = self._loopback_state()
        port, adbd = getprop("service.adb.tcp.port"), getprop("init.svc.adbd")
        if port is None and state is None:      # not on Android: look at whatever is attached
            state = next(iter(self.states.values()), None)
        if state in ("unauthorized", "authorizing"):
            cause, msg = "unauthorized", ("adb is connected but not authorized: accept \"Allow USB debugging?\" on "
                                          "the device's screen")
        elif state == "offline":
            cause, msg = "offline", ("the adb device stays offline after a reconnect: turn USB debugging off and on "
                                     "in Developer options, then rerun")
        elif port is None:
            cause, msg = "unknown", (f"no online adb device (adb connect: {self.answer or 'no answer'}); connect one, "
                                     "or turn on USB debugging")
        elif port in ("", "0", "-1"):
            cause, msg = "rebooted", ("adb's network port is not set, which is so after every reboot: connect a "
                                      "second device by USB, run `adb tcpip 5555` there, then rerun")
        elif port != "5555":
            cause, msg = "unknown", f"adb listens on port {clean(port)}, not 5555: run `adb tcpip 5555`, then rerun"
        elif adbd == "running":
            cause, msg = "unresponsive", ("port 5555 is set and adbd runs, but it does not answer: turn USB debugging "
                                       "off and on in Developer options")
        else:
            cause, msg = "debugging", ("USB debugging looks off (port 5555 is still set, adbd is not running): turn "
                                       "it on in Developer options")
        return NoDevice(msg, cause, self)

    def wait(self):
        """Wait up to ADB_WAIT seconds for the device, with a visible countdown. Returns self once it is
        online; raises NoDevice with the cause as it is then."""
        tty = sys.stderr.isatty()
        end, shown = time.monotonic() + ADB_WAIT, None
        try:
            while (left := end - time.monotonic()) > 0:
                ask = self._loopback_state() in ("unauthorized", "authorizing")
                text = (f"  waiting for adb... {clock(left)} left"
                        + (" (accept \"Allow USB debugging?\" on the screen)" if ask else "") + "; Ctrl-C stops")
                if tty:
                    print(f"\r\033[K{text}", end="", file=sys.stderr, flush=True)
                elif shown is None or shown - left >= QUIET_EVERY:
                    shown = left
                    log(text)
                time.sleep(min(ADB_POLL, left))
                self.serial = self._find(lambda _: None)
                if self.serial:
                    break
        finally:
            if tty:
                print("\r\033[K", end="", file=sys.stderr, flush=True)
        if not self.serial:
            raise self._no_device()
        log(f"  adb is back; device: {self.serial}")
        return self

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


def getprop(name):
    """An Android system property ("" when unset), or None when it can't be read (e.g. not on Android)."""
    try:
        p = subprocess.run([os.path.join(SYSTEM_BIN, "getprop"), name], stdin=subprocess.DEVNULL,
                           capture_output=True, env=system_env())
    except OSError:
        return None
    return p.stdout.decode(errors="replace").strip() if p.returncode == 0 else None


def system_env():
    """The environment without Termux's library overrides, which Android's own tools must not load."""
    return {k: v for k, v in os.environ.items() if k not in ("LD_PRELOAD", "LD_LIBRARY_PATH")}


def open_developer_options():
    """Open Developer options, which closes itself when the user leaves it (no history), so that no
    Settings screen stays behind. Termux's `am` first: it starts screens as Termux, while Android's own
    acts as the shell user, which Termux is not."""
    args = ["start", "-a", "android.settings.APPLICATION_DEVELOPMENT_SETTINGS", "--activity-no-history"]
    own = os.path.join(SYSTEM_BIN, "am")
    termux = shutil.which("am")
    for exe, env in ([(termux, None)] if termux and termux != own else []) + [(own, system_env())]:
        log(f"  running: {shlex.join([exe, *args])}")
        try:
            p = subprocess.run([exe, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, env=env)
        except OSError as e:
            warn(f"couldn't run it: {e}")
            continue
        out = clean(" ".join(p.stdout.decode(errors="replace").split()))
        if p.returncode == 0 and not re.search(r"Error|Exception|Denial", out):
            return True
        warn(f"it failed (exit {p.returncode}): {out[:300] or 'no output'}")
    return False


def termux_package():
    """Termux's package name when apd runs inside it, else None."""
    m = re.match(r"/data/(?:data|user/\d+)/([\w.]+)/files/usr$", os.environ.get("PREFIX", ""))
    return m.group(1) if m else None


def back_to_termux(adb, pkg):
    """Bring Termux to the front again: the settings screen covers it, and an app in the background may
    not come forward by itself, but adb may bring it."""
    try:
        out = adb.text(f"am start -n {pkg}/com.termux.app.TermuxActivity 2>&1")
        if not re.search(r"Error|Exception|Denial", out):
            return
        warn(f"couldn't bring Termux to the front: {clean(out)[:300]}")
    except SeedFail as e:
        warn(f"couldn't bring Termux to the front: {e}")


def guide_to_switch(e):
    """Say what comes next, ask, open Developer options, wait for adb and return to Termux. All guidance
    comes before the question, because the settings screen covers whatever is printed after it."""
    termux = termux_package()
    switch = "on" if e.cause == "debugging" else "off and on"
    warn(str(e))
    log(f"\n  Next: Developer options opens. Scroll to the \"Debugging\" section, turn \"USB debugging\" "
        f"{switch} and confirm.")
    log(f"  apd waits up to {ADB_WAIT / 60:.0f} minutes for adb, "
        + ("brings you back to Termux and" if termux else "then") + " continues this run"
        + ("." if termux else "; come back here when the switch is set."))
    if not confirm("Open Developer options now?"):
        raise e
    if not open_developer_options():
        warn("open it by hand: Settings, System, Developer options, USB debugging")
    adb = e.adb.wait()
    if termux and adb.serial in LOOPBACK:
        back_to_termux(adb, termux)
    return adb


def need_adb(serial):
    """The adb device for a command that can't work without one, checked before any network use. When the
    user can bring adb back on the spot, guide them there and wait; otherwise stop, exit code 2."""
    try:
        try:
            return Adb(serial)
        except NoDevice as e:
            if e.cause in ("debugging", "unresponsive"):
                return guide_to_switch(e)
            if e.cause == "unauthorized":
                warn(str(e))
                return e.adb.wait()
            raise
    except SeedFail as e:
        raise Fail(f"{e}. Nothing was downloaded or changed", 2)


class Seed:
    def __init__(self, path, adb):
        self.path, self.adb = path, adb
        txt = adb.text(f"stat -c %s {shlex.quote(path)}")
        try:
            self.size = int(txt.split()[0])
        except (ValueError, IndexError):
            raise SeedFail(f"could not read size of {path} via adb stat; got {txt!r}")

    def _cmd(self, start, n):
        """dd reading whole blocks around [start, start+n), and how many leading bytes to drop.
        toybox `tail -c +N` reads through the first N bytes; dd's skip= seeks. Block-aligned because the
        tablet's toybox 0.8.0 dd has no iflag=skip_bytes."""
        skip, head = divmod(start, SEED_BS)
        count = -(-(head + n) // SEED_BS)
        return f"dd if={shlex.quote(self.path)} bs={SEED_BS} skip={skip} count={count} 2>/dev/null", head

    def read(self, start, n):
        cmd, head = self._cmd(start, n)
        p = self.adb._run(["-s", self.adb.serial, "exec-out", cmd])
        data = p.stdout[head:head + n]
        if p.returncode != 0 or len(data) != n:
            raise SeedFail(f"seed read wrong: wanted {n}, got {len(data)} at {start}, rc {p.returncode}")
        return data

    def stream(self, start, end, sink):
        cmd, drop = self._cmd(start, end - start)
        p = subprocess.Popen(self.adb.base() + ["exec-out", cmd],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        got = 0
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
        finally:
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdout.close()
            p.stderr.close()


# ---------------------------------------------------------------- zip parsing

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


# ---------------------------------------------------------------- is a patch worth it (cost model)

class Rates:
    """Link and device speeds for the cost model, kept in <cache root>/rates.json as moving averages.
    APKDELTA_RATES="bw_Bps=150000,patch_Bps=7e6" pins values (no learning for those keys)."""

    def __init__(self, root):
        self.path = os.path.join(os.path.abspath(root), "rates.json")
        stored = read_json(self.path)
        self.data = {k: v for k, v in stored.items()
                     if k in RATE_DEFAULTS and isinstance(v, (int, float)) and v > 0}
        if stored.get("format") != RATES_FORMAT:
            self.data.pop("rebuild_Bps", None)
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

    def current(self):
        """(rates, sources): pinned, else stored, else default."""
        r, src = {}, {}
        for k, d in RATE_DEFAULTS.items():
            if k in self.pinned:
                r[k], src[k] = self.pinned[k], "pinned"
            elif k in self.data:
                r[k], src[k] = self.data[k], "measured"
            else:
                r[k], src[k] = d, "default"
        return r, src

    def learn(self, remote):
        """The download speed of this run's larger transfers."""
        big = [(b, t) for b, t in (remote.body if remote else []) if b >= 256 * 1024 and t > 0]
        if big:
            self.update({"bw_Bps": sum(b for b, _ in big) / sum(t for _, t in big)})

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


def release_patch_verdict(patch, full, left, r, w=LINK_WEIGHT, min_saved=MIN_SAVED):
    """(worth, reason) for a release patch against a full download of the `left` bytes. Download time is
    weighted, because the link is shared."""
    mine = w * patch / r["bw_Bps"] + full / r["patch_Bps"]
    other = w * left / r["bw_Bps"]
    detail = (f"{mb(patch)} to fetch and ~{full / r['patch_Bps']:.0f} s of rebuilding, against {mb(left)} "
              f"by full download")
    if left - patch < min_saved:
        return False, f"the patch would save less than {mb(min_saved)}; {detail}"
    return mine < other, detail


def patch_verdict(patch, full, r, w=LINK_WEIGHT, min_saved=MIN_SAVED):
    """(worth, reason) for downloading a patch and rebuilding, against one full download."""
    benefit = w * (full - patch) / r["bw_Bps"]
    overhead = full / r["rebuild_Bps"]
    detail = (f"saves {mb(full - patch)}, ~{benefit:.0f} s of shared-link time (x{w:g}), "
              f"for ~{overhead:.0f} s of rebuilding")
    if full - patch < min_saved:
        return False, f"it would save less than {mb(min_saved)}; {detail}"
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


def patch_assets(rel, asset):
    """Update patches for this APK asset in the same release (bspatch.patch_name: <stem>.from-<hex16>.apkpatch).
    One without a SHA-256 digest is ignored."""
    rx = re.compile(re.escape(asset["name"].removesuffix(".apk")) + r"\.from-([0-9a-f]{16})\.apkpatch")
    out = []
    for a in rel.get("assets", []):
        m = rx.fullmatch(a["name"])
        if m and DIGEST.fullmatch(a.get("digest") or ""):
            out.append(dict(a, src=m.group(1)))
    return out


def describe(tag, asset, private=False):
    m = DIGEST.fullmatch(asset.get("digest") or "")
    if not m:
        raise Fail(f"{clean(asset['name'])} in {clean(tag)} has no SHA-256 digest; refusing it", 4)
    # A private repo's browser URL needs a web login; its API asset URL takes the token.
    url = asset["url"] if private else asset["browser_download_url"]
    return dict(tag=tag, name=asset["name"], size=asset["size"], sha=m.group(1), url=url,
                uploaded=asset.get("created_at") or "",
                patches=[dict(describe(tag, p, private), src=p["src"]) for p in asset.get("patches", ())])


def release_by_tag(api, cfg, tag, token=None):
    rel = http_json(f"{api}/repos/{cfg['repo']}/releases/tags/{urllib.parse.quote(tag, safe='')}", token)
    asset = match_asset(rel, cfg["asset"])
    if not asset:
        raise Fail(f"release {clean(tag)} has no asset matching {cfg['asset']!r}", 3)
    return describe(tag, dict(asset, patches=patch_assets(rel, asset)), cfg["private"])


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
        cands.append((key, r["tag_name"], dict(asset, patches=patch_assets(r, asset))))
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
        rels = http_json(f"{api}/repos/{repo}/releases?per_page=100")
    except Fail as e:
        if " 404 " not in f" {e} ":
            raise
        token = github_token()
        rels = http_json(f"{api}/repos/{repo}/releases?per_page=100", token)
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
        if not fnmatch.fnmatchcase(name, pattern) or name.endswith((".sha256", ".part", ".part.json", ".apkpatch")):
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
    """The .part file: always a prefix of the target. .part.json records which target it belongs to."""

    def __init__(self, final, rel):
        self.path, self.meta = final + ".part", final + ".part.json"
        self.rel = rel
        self.have, self.note = 0, None
        if not os.path.exists(self.path):
            return
        m = read_json(self.meta)
        size = os.path.getsize(self.path)
        if m.get("sha256") != rel["sha"] or m.get("size") != rel["size"]:
            self.note = "partial file belongs to another or unknown asset; it will be overwritten"
        elif size > rel["size"]:
            self.note = "partial file is larger than the asset; it will be overwritten"
        else:
            self.have = size

    def restart(self):
        open(self.path, "wb").close()
        write_json(self.meta, {"sha256": self.rel["sha"], "size": self.rel["size"]})
        self.have = 0

    def discard(self):
        for p in (self.path, self.meta):
            if os.path.exists(p):
                log(f"  removing {p}")
                os.remove(p)
        self.have = 0


class PatchState:
    """Remembers that a patch failed for an app: later runs download in full until --delta."""

    def __init__(self, appdir):
        self.path = os.path.join(appdir, "state.json")

    def failure(self):
        f = read_json(self.path).get("delta_failed")
        return f if isinstance(f, dict) else None

    def record(self, tag, reason):
        write_json(self.path, {"delta_failed": {"utc": utcnow(), "tag": tag, "reason": reason}})
        warn(f"patch failure recorded in {self.path}; later runs download in full (retry with --delta)")

    def clear(self):
        if os.path.exists(self.path):
            os.remove(self.path)
            log(f"  the patch worked; removed {self.path}")


# ---------------------------------------------------------------- transfer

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


def transfer(rel, final, part, remote):
    """Download the release's APK to `final`, resuming a partial file, and verify it."""
    size = rel["size"]
    os.makedirs(os.path.dirname(final), exist_ok=True)
    resumed = part.have > 0
    banner("Full resumable download")
    if resumed:
        log(f"  resuming {part.path} at {mb(part.have)}")
    else:
        part.restart()
    download(part, remote, size)
    banner("Verify")
    complete = verify(part.path, size, rel["sha"])
    if not complete:
        warn("size or SHA-256 mismatch against the release digest")
        part.discard()
        if resumed:                     # its older bytes may be the bad ones
            banner("Full download from byte 0")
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
    os.replace(part.path, final)
    if os.path.exists(part.meta):
        os.remove(part.meta)
    log(f"  OK: {final}")
    log(f"  network used: {mb(remote.bytes)} in {remote.requests} request(s)")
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
        raise Fail(f"{e}. APK kept at {apk}; a rerun installs it without downloading", 1)
    was_running = app_running(adb, pkg)
    prepared = prepare(adb, pkg, apk)
    cmd = adb.base() + ["install", "-r", apk]
    log(f"  running: {shlex.join(cmd)}")
    rc = run_with_counter(cmd)
    if rc != 0:
        if prepared:
            softfog_broadcast(adb, pkg, SOFTFOG_ABANDONED)
        raise Fail(f"adb install failed (exit {rc}); APK kept at {apk}", 1)
    banner("Installed package")
    try:
        log(adb.text(f"pm path {pkg}"))
        log(adb.text(f"dumpsys package {pkg} | grep -E 'versionName|primaryCpuAbi|lastUpdateTime'"))
    except SeedFail as e:
        warn(f"installed, but reading package details failed: {e}")
    reopen(getattr(a, "reopen", None), adb, pkg, was_running)


SOFTFOG_RECEIVER = "app.softfog.core.update.PrepareUpdateReceiver"
SOFTFOG_PREPARE = "app.softfog.core.PREPARE_UPDATE"
SOFTFOG_ABANDONED = "app.softfog.core.UPDATE_ABANDONED"


def softfog_broadcast(adb, pkg, action):
    """Sends a SoftFog Core update broadcast to the app (core D-015); returns am's output, or None."""
    try:
        return adb.text(f"am broadcast -n {shlex.quote(pkg + '/' + SOFTFOG_RECEIVER)} -a {action}")
    except SeedFail as e:
        warn(f"couldn't reach {pkg} with {action}: {e}")
        return None


def broadcast_answer(out):
    """`Broadcast completed: result=1, data="ready"` -> (1, "ready"); (None, None) when absent."""
    m = re.search(r'Broadcast completed: result=(-?\d+)(?:, data="(.*)")?', out or "")
    return (int(m.group(1)), m.group(2)) if m else (None, None)


def prepare(adb, pkg, apk):
    """Asks a SoftFog app to get ready before it is replaced (core D-015): its busy hook pauses work
    that the new version resumes. Apps without SoftFog Core don't answer and install as before.
    Returns True when the app prepared, so a failed install can tell it to undo that."""
    code, data = broadcast_answer(softfog_broadcast(adb, pkg, SOFTFOG_PREPARE))
    if data == "ready":
        log(f"  {pkg} is ready to be updated (its work in progress is paused; the new version resumes it)")
        return True
    if data and data.startswith("busy"):
        raise Fail(f"{pkg} can't be updated right now ({data}); try again when it has finished. APK kept at {apk}", 1)
    return False


def should_reopen(choice, was_running):
    """--open always, --no-open never, otherwise only an app that was running (Android stops it to install)."""
    return {"always": True, "never": False}.get(choice, was_running)


def app_running(adb, pkg):
    """True when the app has a process; unknown counts as not running."""
    try:
        return bool(adb.text(f"pidof {shlex.quote(pkg)} || true").strip())
    except SeedFail as e:
        warn(f"couldn't tell whether {pkg} is running: {e}")
        return False


def launcher_activity(listing, pkg):
    """The first component of `pkg` in the output of `cmd package query-activities --components`, or None."""
    return next((c for c in map(str.strip, listing.splitlines()) if c.startswith(f"{pkg}/")), None)


def reopen(choice, adb, pkg, was_running):
    """Android stops an app while it replaces it and never reopens it; adb may start it again."""
    if not should_reopen(choice, was_running):
        log(f"\n  not reopening {pkg} ({'--no-open' if choice == 'never' else 'it was not running'})")
        return
    try:
        # Not `monkey`: on Android 10 it always ends by unfreezing the rotation, which turns auto-rotate on.
        # A bare package name stands for its launcher activities.
        activity = launcher_activity(adb.text(f"cmd package query-activities --components {shlex.quote(pkg)}"), pkg)
        if not activity:
            warn(f"installed, but {pkg} has no launcher activity to reopen")
            return
        out = adb.text("am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER"
                       f" -n {shlex.quote(activity)} 2>&1")
        if re.search(r"Error|Exception|Denial", out):
            warn(f"installed, but reopening {pkg} failed: {clean(out)[:300]}")
            return
        log(f"\n  reopened {pkg}")
    except SeedFail as e:
        warn(f"installed, but reopening {pkg} failed: {e}")


CACHE_SUFFIXES = (".apk", ".apk.sha256", ".part", ".part.json", ".sha256", ".apkpatch")


def prune_candidates(appdir, current):
    """Cached files (and leftover partials) in tag directories older than `current`, by file time."""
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
            old += files
    return old


def delete_files(files, title, question):
    """List files with sizes under a banner, ask once, delete them and any directory left empty."""
    files = [f for f in files if os.path.isfile(f)]
    if not files:
        return False
    banner(title)
    total = 0
    for f in files:
        total += os.path.getsize(f)
        log(f"  {mb(os.path.getsize(f)):>10}  {f}")
    if not confirm(f"{question} ({mb(total)})?"):
        log("  kept")
        return False
    for f in files:
        os.remove(f)
        log(f"  removed {f}")
    for d in sorted({os.path.dirname(f) for f in files}, reverse=True):
        if os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
            log(f"  removed directory {d}")
    return True


# ---------------------------------------------------------------- installed build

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


if __name__ == "__main__":
    sys.exit("apkdelta.py is a part of apd; run apd.py (the apd fish function)")
