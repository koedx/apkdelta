"""Local tests: synthetic APKs, a Range-capable mock GitHub, and a fake adb. No device or network needed.

Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import contextlib, hashlib, http.server, importlib.util, io, json, os, random, shutil, struct
import subprocess, sys, tempfile, threading, unittest, zipfile
from unittest import mock

sys.dont_write_bytecode = True
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import apd  # noqa: E402
ad = apd.ad

PKG = "com.example.app"
# Flow tests pin the cost model to a slow link so the loopback server never flips a patch to full.
SLOW_LINK = "bw_Bps=200000"

FAKE_ADB = r'''#!/usr/bin/env python3
import os, re, subprocess, sys
env = os.environ
args = sys.argv[1:]
# FAKE_DEVICES: "name[=state],..."; with ";" it is a sequence, one step further at each `adb devices`.
steps, turns = env.get("FAKE_DEVICES", "emulator-5554").split(";"), env["FAKE_LOG"] + ".turns"
turn = os.path.getsize(turns) if os.path.exists(turns) else 0
if args[0] == "devices":
    turn += 1
    with open(turns, "a") as f: f.write("x")
now = [(d.split("=") + ["device"])[:2] for d in steps[min(max(turn, 1), len(steps)) - 1].split(",") if d]
devices = [name for name, state in now if state == "device"]
if args[0] == "devices":
    print("List of devices attached")
    for d in now: print("\t".join(d))
    sys.exit(0)
if args[0] in ("connect", "disconnect", "reconnect"):
    with open(env["FAKE_LOG"] + ".calls", "a") as f: f.write(" ".join(args) + "\n")
    if args[0] == "connect": print("* daemon started successfully", file=sys.stderr); print(env.get("FAKE_ANSWER", ""))
    sys.exit(0)
assert args[0] == "-s"
serial, verb, rest = args[1], args[2], args[3:]
if serial not in devices: sys.exit("error: device not found")
apk, pkg = env.get("FAKE_INSTALLED", ""), "com.example.app"
if verb == "shell":
    cmd = rest[0]
    if cmd.startswith("pm list packages"):
        asked = cmd.split()[-1]
        if apk and asked in [pkg, *env.get("FAKE_EXTRA_PKGS", "").split(",")]: print("package:" + asked)
    elif cmd.startswith("pm path"): print("package:" + env.get("FAKE_BASE", "/data/app/x==/base.apk"))
    elif cmd.startswith("stat"): print(os.path.getsize(apk))
    elif cmd.startswith("dumpsys"):
        print("    versionCode=" + env.get("FAKE_VC", "7") + " minSdk=21 targetSdk=34")
        print("    versionName=1.0")
    elif cmd.startswith("sha256sum"):
        if env.get("FAKE_NO_SHA256SUM"): sys.exit("/system/bin/sh: sha256sum: not found")
        with open(env.get("FAKE_SHA_LOG", os.devnull), "a") as f: f.write("hashed\n")
        print(__import__("hashlib").sha256(open(apk, "rb").read()).hexdigest() + "  /data/app/x==/base.apk")
    elif cmd.startswith("pidof"):
        if env.get("FAKE_RUNNING"): print("4242")
    elif cmd.startswith("cmd package query-activities --components"):
        print(env.get("FAKE_LAUNCHER", cmd.split()[-1] + "/.Main"))
    elif cmd.startswith("am start -a android.intent.action.MAIN"):
        with open(env["FAKE_LOG"], "a") as f: f.write("open " + cmd.split(" -n ")[1].split("/")[0].strip("'") + "\n")
        print(env.get("FAKE_OPEN", "Starting: Intent { }"))
    elif cmd.startswith("am start"):
        with open(env["FAKE_LOG"] + ".front", "a") as f: f.write(cmd + "\n")
        print(env.get("FAKE_FRONT", "Starting: Intent { }"))
    elif cmd.startswith("am broadcast"):
        action = cmd.split()[-1]
        with open(env["FAKE_LOG"], "a") as f: f.write("broadcast " + action + "\n")
        answer = env.get("FAKE_PREPARE", "")
        print("Broadcasting: Intent { act=" + action + " }")
        if answer and action.endswith("PREPARE_UPDATE"):
            print("Broadcast completed: result=" + ("1" if answer == "ready" else "0") + ', data="' + answer + '"')
        else:
            print("Broadcast completed: result=0")
    else: sys.exit("unknown shell command " + cmd)
elif verb == "exec-out":
    with open(env["FAKE_LOG"] + ".reads", "a") as f: f.write("read\n")
    m = re.fullmatch(r"dd if=\S+ bs=(\d+) skip=(\d+) count=(\d+) 2>/dev/null", rest[0])
    bs, skip, count = (int(g) for g in m.groups())
    start, n = bs * skip, bs * count
    data = open(apk, "rb").read()[start:start + n]
    limit = int(env.get("FAKE_TRUNCATE_OVER", "0"))
    if limit and n > limit: data = b"x" * (limit // 2)
    sys.stdout.buffer.write(data)
elif verb == "install":
    with open(env["FAKE_LOG"], "a") as f: f.write(" ".join([serial, *rest]) + "\n")
    if env.get("FAKE_INSTALL_SLEEP"): __import__("time").sleep(float(env["FAKE_INSTALL_SLEEP"]))
    if env.get("FAKE_INSTALL_FAIL"): sys.exit(1)
    print("Success")
'''


# Android's getprop (FAKE_PORT unset: not on Android) and `am`, Termux's or the system's.
FAKE_GETPROP = """#!/bin/sh
[ -n "${FAKE_PORT+x}" ] || exit 1
case "$1" in service.adb.tcp.port) echo "$FAKE_PORT";; init.svc.adbd) echo "$FAKE_ADBD";; esac
"""
FAKE_AM = """#!/bin/sh
echo "NAME $*" >> "$FAKE_LOG.am"
case " $FAKE_AM_FAIL " in *" NAME "*) echo "Error: Activity not started"; esac
"""


def make_apk(path, entries, cert=None, v1=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for name, data in entries:
            z.writestr(zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0)), data)
        if v1:
            z.writestr(zipfile.ZipInfo("META-INF/CERT.RSA", (2020, 1, 1, 0, 0, 0)), v1,
                       compress_type=zipfile.ZIP_DEFLATED)
    raw = bytearray(buf.getvalue())
    if cert:
        def lp(b): return struct.pack("<I", len(b)) + b
        signed = lp(b"") + lp(lp(cert)) + lp(b"")
        value = lp(lp(lp(signed) + lp(b"") + lp(b"")))
        pair = struct.pack("<QI", len(value) + 4, 0x7109871A) + value
        size = len(pair) + 24
        block = struct.pack("<Q", size) + pair + struct.pack("<Q", size) + b"APK Sig Block 42"
        eocd = raw.rfind(b"PK\x05\x06")
        cd = struct.unpack_from("<I", raw, eocd + 16)[0]
        struct.pack_into("<I", raw, eocd + 16, cd + len(block))
        raw[cd:cd] = block
    with open(path, "wb") as f:
        f.write(raw)
    return bytes(raw)


class Hub:
    """Mock GitHub: releases API plus an asset host that redirects and serves single ranges."""

    def __init__(self):
        self.releases, self.files = [], {}
        self.cut_after = None      # total asset bytes to serve before every connection is dropped
        self.served = 0
        self.api_hits = 0
        self.token = None          # set: the repo is private and the API wants this token
        self.script = {}           # first path part (repos, dl, signed) -> answers to give first: (code, headers) or None
        self.auth_seen = []        # (path, Authorization) for every request that carried one
        hub = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, body, headers=()):
                self.send_response(code)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                p = self.path.split("?")[0]
                step = (hub.script.get(p.split("/")[1]) or [None]).pop(0)
                if step:
                    return self.send(step[0], b"{}", list(step[1].items()))
                auth = self.headers.get("Authorization")
                if auth:
                    hub.auth_seen.append((p, auth))
                authorized = hub.token is None or auth == f"Bearer {hub.token}"
                if p.startswith("/repos/") and "/releases/assets/" in p:
                    # Private asset: the API redirects to a signed URL when asked for bytes.
                    if not authorized or self.headers.get("Accept") != "application/octet-stream":
                        return self.send(404, b"{}")
                    return self.send(302, b"", [("Location", "/signed/" + p.split("/releases/assets/", 1)[1])])
                if p.startswith("/repos/"):
                    hub.api_hits += 1
                    if not authorized:
                        return self.send(404, b"{}")
                    if p.endswith("/releases"):
                        return self.send(200, json.dumps(hub.releases).encode())
                    tag = p.rsplit("/", 1)[1].replace("%2F", "/")
                    for r in hub.releases:
                        if r["tag_name"] == tag:
                            return self.send(200, json.dumps(r).encode())
                    return self.send(404, b"{}")
                if p.startswith("/dl/"):
                    return self.send(302, b"", [("Location", "/signed/" + p[4:])])
                if auth:   # signed storage URLs reject a second credential
                    return self.send(400, b"")
                data = hub.files[p[len("/signed/"):]]
                a, b = self.headers["Range"].split("=")[1].split("-")
                a, b = int(a), min(int(b), len(data) - 1)
                body = data[a:b + 1]
                short = body
                if hub.cut_after is not None:
                    short = body[:max(hub.cut_after - hub.served, 0)]
                hub.served += len(short)
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(short)
                if len(short) < len(body):
                    self.close_connection = True

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, tag, data, digest=True, prerelease=False, draft=False, published="2026-01-01T00:00:00Z",
            name="App-armv7.apk"):
        key = f"{tag}/{name}"
        self.files[key] = data
        self.releases = [r for r in self.releases if r["tag_name"] != tag]
        self.releases.append(dict(
            tag_name=tag, draft=draft, prerelease=prerelease, published_at=published,
            assets=[dict(name=name, size=len(data), browser_download_url=f"{self.url}/dl/{key}",
                         url=f"{self.url}/repos/o/r/releases/assets/{key}",
                         digest="sha256:" + hashlib.sha256(data).hexdigest() if digest else None)]))


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.certdir = tempfile.mkdtemp()
        cls.cert = cls.p7 = None
        if shutil.which("openssl"):
            d = cls.certdir
            run = lambda *a: subprocess.run(a, check=True, capture_output=True).stdout
            run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{d}/k.pem",
                "-out", f"{d}/c.pem", "-days", "2", "-subj", "/CN=Test Signer/O=apkdelta tests/C=US")
            cls.cert = run("openssl", "x509", "-in", f"{d}/c.pem", "-outform", "DER")
            cls.p7 = run("openssl", "crl2pkcs7", "-nocrl", "-certfile", f"{d}/c.pem", "-outform", "DER")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.certdir)

    def setUp(self):
        if not self.cert:
            self.skipTest("openssl needed to make a test certificate")
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        j = lambda *p: os.path.join(self.tmp, *p)
        self.cache, self.apps, bindir = j("apks"), j("apps"), j("bin")
        os.makedirs(self.apps)
        os.makedirs(bindir)
        self.config()
        with open(j("bin", "adb"), "w") as f:
            f.write(FAKE_ADB)
        os.chmod(j("bin", "adb"), 0o755)
        os.makedirs(j("system"))
        for path, text in ((j("system", "getprop"), FAKE_GETPROP), (j("bin", "am"), FAKE_AM.replace("NAME", "termux")),
                           (j("system", "am"), FAKE_AM.replace("NAME", "system"))):
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)
        patch = mock.patch.object(ad, "SYSTEM_BIN", j("system"))
        patch.start()
        self.addCleanup(patch.stop)
        rnd = random.Random(1)
        lib, assets, small = rnd.randbytes(5_000_000), rnd.randbytes(2_000_000), rnd.randbytes(300)
        self.v1 = make_apk(j("v1.apk"), [("classes.dex", rnd.randbytes(900_000)), ("lib/a.so", lib),
                                         ("res/x", small), ("assets/b", assets)], self.cert)
        self.v2 = make_apk(j("v2.apk"), [("classes.dex", rnd.randbytes(1_000_000)), ("lib/a.so", lib),
                                         ("res/x", small), ("assets/b", assets)], self.cert)
        self.hub = Hub()
        self.addCleanup(self.hub.server.server_close)
        self.addCleanup(self.hub.server.shutdown)
        self.hub.add("v2", self.v2)
        self.installlog = j("install.log")
        self.env = dict(PATH=bindir + os.pathsep + os.environ["PATH"], FAKE_LOG=self.installlog,
                        FAKE_INSTALLED=j("v1.apk"), APKDELTA_RATES=SLOW_LINK)
        self.final = j("apks", "ex", "v2", "App-armv7.apk")

    def config(self, latest="newest", asset="App-*.apk", private=None):
        with open(os.path.join(self.apps, "ex.toml"), "w") as f:
            f.write(f'repo = "o/r"\nasset = "{asset}"\npackage = "{PKG}"\nlatest = "{latest}"\n')
            if private is not None:
                f.write(f"private = {'true' if private else 'false'}\n")

    def go(self, *args, answers="y\ny\n", env=None, verb="install", apps=("ex",)):
        out, err = io.StringIO(), io.StringIO()
        e = {**self.env, **(env or {})}
        argv = [verb, *apps, *args, "--dir", self.cache, "--apps", self.apps, "--api", self.hub.url]
        which = ad.shutil.which
        no_gh = lambda name, *a, **k: None if name == "gh" else which(name, *a, **k)
        with mock.patch.dict(os.environ, e), mock.patch.object(sys, "stdin", io.StringIO(answers)), \
                mock.patch.object(ad.shutil, "which", no_gh), \
                mock.patch.object(ad.time, "sleep", lambda s: None), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            os.environ.pop("ANDROID_SERIAL", None)
            for name in ad.TOKEN_ENV:
                if name not in (env or {}):
                    os.environ.pop(name, None)
            rc = apd.main(argv)
        self.out, self.log = out.getvalue(), err.getvalue()
        return rc

    def check(self, *names, env=None):
        """apd check NAMES; returns the exit code, sets self.out and self.log. Answers nothing."""
        out, err = io.StringIO(), io.StringIO()
        argv = ["check", *names, "--dir", self.cache, "--apps", self.apps, "--api", self.hub.url]
        which = ad.shutil.which
        no_gh = lambda name, *a, **k: None if name == "gh" else which(name, *a, **k)
        with mock.patch.dict(os.environ, {**self.env, **(env or {})}), \
                mock.patch.object(sys, "stdin", io.StringIO("")), \
                mock.patch.object(ad.shutil, "which", no_gh), \
                mock.patch.object(ad.time, "sleep", lambda s: None), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            os.environ.pop("ANDROID_SERIAL", None)
            for name in ad.TOKEN_ENV:
                os.environ.pop(name, None)
            rc = apd.main(argv)
        self.out, self.log = out.getvalue(), err.getvalue()
        self.assertNotIn("[y/N]", self.log)
        return rc

    def ok(self, *args, **kw):
        rc = self.go(*args, **kw)
        self.assertEqual(rc, 0, self.log)

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def adb_log(self):
        return self.read(self.installlog).decode().splitlines() if os.path.exists(self.installlog) else []

    def installs(self):
        return [l for l in self.adb_log() if not l.startswith(("open ", "broadcast "))]

    def opens(self):
        return [l for l in self.adb_log() if l.startswith("open ")]

    def state(self):
        return os.path.join(self.cache, "ex", "state.json")

    def make_part(self, data, seed=False):
        os.makedirs(os.path.dirname(self.final), exist_ok=True)
        with open(self.final + ".part", "wb") as f:
            f.write(data)
        with open(self.final + ".part.json", "w") as f:
            json.dump(dict(sha256=hashlib.sha256(self.v2).hexdigest(), size=len(self.v2), seed=seed), f)


class Flows(Base):
    def test_full_update(self):
        self.ok()
        self.assertEqual(self.read(self.final), self.v2)
        self.assertIn("mode      : full download (no usable patch", self.log)
        self.assertEqual(self.hub.served, len(self.v2) + 1, self.log)     # +1: redirect probe byte
        self.assertEqual(self.installs(), [f"emulator-5554 -r {self.final}"])
        self.assertEqual(self.out.strip(), self.final)
        self.assertNotIn("Signing certificate", self.log)
        self.assertFalse(os.path.exists(self.final + ".part"))
        self.assertFalse(os.path.exists(self.final + ".part.json"))

    def test_one_prompt_covers_download_and_install(self):
        self.ok(answers="y\n")
        self.assertEqual(len(self.installs()), 1)
        self.assertEqual(self.log.count("[y/N]"), 1)

    def test_declined_and_dry_run_write_nothing(self):
        for args, ans in ((("--dry-run",), ""), ((), "n\n"), ((), "")):
            self.ok(*args, answers=ans)
            self.assertFalse(os.path.exists(self.cache))
            self.assertEqual(self.installs(), [])

    def test_first_install_shows_certificate(self):
        self.ok(env={"FAKE_INSTALLED": ""})
        fp = hashlib.sha256(self.cert).hexdigest().upper()
        self.assertIn(":".join(fp[i:i + 2] for i in range(0, 64, 2)), self.log)
        self.assertIn("CN=Test Signer, O=apkdelta tests", self.log.replace("C=US, ", ""))
        self.assertLess(self.log.index("SHA-256 :"), self.log.index("[y/N]"))
        self.assertEqual(self.read(self.final), self.v2)

    def test_first_install_v1_certificate(self):
        data = make_apk(os.path.join(self.tmp, "s.apk"), [("a", b"1" * 100)], v1=self.p7)
        self.hub.add("v2", data)
        self.ok(env={"FAKE_INSTALLED": ""})
        self.assertIn("schemes : v1", self.log)
        self.assertIn("CN=Test Signer", self.log)

    def test_first_install_without_certificate_is_refused(self):
        self.hub.add("v2", make_apk(os.path.join(self.tmp, "s.apk"), [("a", b"1" * 100)]))
        self.assertEqual(self.go(env={"FAKE_INSTALLED": ""}), 4, self.log)
        self.assertEqual(self.installs(), [])

    def test_cached_tag_installs_offline(self):
        self.ok("v2", "--no-install")
        self.assertEqual(self.installs(), [])
        self.hub.releases, self.hub.files, self.hub.api_hits = [], {}, 0
        self.hub.server.shutdown()
        self.hub.server.server_close()
        self.ok("v2")
        self.assertEqual(self.hub.api_hits, 0)
        self.assertEqual(len(self.installs()), 1)
        self.assertEqual(self.go(), 3)                       # latest needs the network
        self.assertIn("cached tags installable offline", self.log)

    def test_reopens_only_a_running_app(self):
        self.ok(env={"FAKE_RUNNING": "1"})
        self.assertEqual(self.opens(), [f"open {PKG}"])
        self.assertIn(f"reopened {PKG}", self.log)

    def test_reopen_failures_are_warnings(self):
        for env, said in (({"FAKE_LAUNCHER": "No activities found"}, "no launcher activity to reopen"),
                          ({"FAKE_OPEN": "Error: Activity class does not exist."}, "reopening " + PKG + " failed")):
            with self.subTest(env=env):
                self.ok(env={"FAKE_RUNNING": "1", **env})
                self.assertIn(said, self.log)
                self.assertNotIn(f"reopened {PKG}", self.log)

    def test_launcher_activity(self):
        self.assertEqual(ad.launcher_activity("a.b/.Main\na.b/.Other\n", "a.b"), "a.b/.Main")
        self.assertEqual(ad.launcher_activity("a.b.c/.Main\n  a.b/x.y.Main$Alias\n", "a.b"), "a.b/x.y.Main$Alias")
        self.assertIsNone(ad.launcher_activity("android/com.android.internal.app.ResolverActivity\n", "a.b"))
        self.assertIsNone(ad.launcher_activity("No activities found\n", "a.b"))

    def test_not_running_stays_closed(self):
        self.ok()
        self.assertEqual(self.opens(), [])
        self.assertIn("it was not running", self.log)

    def test_open_flags(self):
        self.ok("--open")
        self.assertEqual(self.opens(), [f"open {PKG}"])
        self.ok("--no-open", env={"FAKE_RUNNING": "1"})
        self.assertEqual(self.opens(), [f"open {PKG}"])  # still only the first one
        self.assertIn("--no-open", self.log)

    def broadcasts(self):
        return [line.split()[1] for line in self.adb_log() if line.startswith("broadcast ")]

    def test_prepares_a_softfog_app(self):
        self.ok(env={"FAKE_PREPARE": "ready"})
        self.assertEqual(self.broadcasts(), ["app.softfog.core.PREPARE_UPDATE"])
        self.assertIn("ready to be updated", self.log)
        self.assertEqual(len(self.installs()), 1)

    def test_busy_softfog_app_is_not_installed(self):
        self.assertEqual(self.go(env={"FAKE_PREPARE": "busy: a benchmark is running"}), 1)
        self.assertEqual(self.installs(), [])
        self.assertIn("can't be updated right now", self.log)

    def test_failed_install_tells_the_app(self):
        self.assertEqual(self.go(env={"FAKE_PREPARE": "ready", "FAKE_INSTALL_FAIL": "1"}), 1)
        self.assertEqual(self.broadcasts(), ["app.softfog.core.PREPARE_UPDATE", "app.softfog.core.UPDATE_ABANDONED"])

    def test_other_apps_install_as_before(self):
        self.ok()
        self.assertEqual(self.broadcasts(), ["app.softfog.core.PREPARE_UPDATE"])
        self.assertNotIn("ready to be updated", self.log)

    def test_broadcast_answer(self):
        self.assertEqual(ad.broadcast_answer('Broadcast completed: result=1, data="ready"'), (1, "ready"))
        self.assertEqual(ad.broadcast_answer("Broadcast completed: result=0"), (0, None))
        self.assertEqual(ad.broadcast_answer(None), (None, None))

    def test_should_reopen(self):
        self.assertTrue(ad.should_reopen(None, True))
        self.assertFalse(ad.should_reopen(None, False))
        self.assertTrue(ad.should_reopen("always", False))
        self.assertFalse(ad.should_reopen("never", True))

    def test_install_failure_keeps_apk(self):
        self.assertEqual(self.go(env={"FAKE_INSTALL_FAIL": "1"}), 1)
        self.assertEqual(self.read(self.final), self.v2)

    def test_slow_install_shows_elapsed_lines(self):
        with mock.patch.object(ad, "TICK", 0.1), mock.patch.object(ad, "QUIET_EVERY", 0.3):
            self.ok(env={"FAKE_INSTALL_SLEEP": "1.0"})
        self.assertGreaterEqual(self.log.count("installing... 0:00 elapsed"), 2, self.log)
        self.assertIn("adb install finished in 0:01 (exit 0)", self.log)
        self.assertIn("  Success", self.log)
        self.assertEqual(len(self.installs()), 1)

    def test_fast_install_prints_no_counter(self):
        self.ok()
        self.assertNotIn("elapsed", self.log)
        self.assertIn("adb install finished in 0:0", self.log)

    def test_no_adb_downloads_full_when_not_installing(self):
        self.ok("--no-install", env={"FAKE_DEVICES": ""})
        self.assertEqual(self.read(self.final), self.v2)
        self.assertIn("installed state unknown", self.log)

    def test_adb_lost_before_the_install_keeps_the_apk(self):
        self.assertEqual(self.go(env={"FAKE_DEVICES": "emulator-5554;", "FAKE_PORT": "5555"}), 1, self.log)
        self.assertEqual(self.read(self.final), self.v2)
        self.assertIn("USB debugging looks off", self.log)
        self.assertIn(f"APK kept at {self.final}", self.log)

    def test_device_choice(self):
        self.ok(env={"FAKE_DEVICES": "192.168.1.9:5555,emulator-5554"})
        self.assertTrue(self.installs()[0].startswith("emulator-5554 "))
        self.assertEqual(self.go("--serial", "192.168.1.9:5555", "--dry-run",
                                 env={"FAKE_DEVICES": "192.168.1.9:5555,abc"}), 0)
        self.assertIn("adb -s 192.168.1.9:5555 install", self.log)
        self.assertEqual(self.go("--dry-run", env={"FAKE_DEVICES": "192.168.1.9:5555,abc"}), 2)
        self.assertIn("several adb devices", self.log)
        self.assertEqual(self.go("--serial", "gone", "--dry-run"), 2)
        self.assertIn("adb device gone is not connected (online: emulator-5554)", self.log)
        self.ok("--serial", "localhost:5555", "--dry-run")          # another name of the same device
        self.assertIn("adb device: emulator-5554", self.log)

    def test_prune_offers_older_only_and_asks(self):
        self.hub.add("v1", self.v1, published="2025-01-01T00:00:00Z")
        self.ok("v1")
        old = os.path.join(self.cache, "ex", "v1", "App-armv7.apk")
        os.utime(old, (1, 1))
        os.utime(old + ".sha256", (1, 1))
        self.ok("v2", answers="y\nn\n")
        self.assertTrue(os.path.exists(old))
        self.ok("v2", answers="y\ny\n")
        self.assertFalse(os.path.exists(os.path.dirname(old)))
        self.assertTrue(os.path.exists(self.final))
        self.ok("v2", answers="y\n")
        self.assertIn("no older cached APKs", self.log)


class Preflight(Base):
    """No adb device: the cause, the guided way back, and stopping before any network use."""
    OFF = {"FAKE_PORT": "5555", "FAKE_ADBD": "stopped", "FAKE_DEVICES": "",
           "FAKE_ANSWER": "failed to connect to 'localhost:5555': Connection refused"}
    BACK = {**OFF, "FAKE_DEVICES": ";;;;localhost:5555"}

    def side(self, name):
        path = f"{self.installlog}.{name}"
        return self.read(path).decode().splitlines() if os.path.exists(path) else []

    def stops(self, *args, says=(), asks=False, **kw):
        self.assertEqual(self.go(*args, **kw), 2, self.log)
        self.assertEqual(self.hub.api_hits, 0)
        self.assertFalse(os.path.exists(self.final))
        self.assertEqual("[y/N]" in self.log, asks, self.log)
        for text in says:
            self.assertIn(text, self.log)

    def test_debugging_off_guides_waits_and_goes_on(self):
        for verb in ("upgrade", "install"):
            with self.subTest(verb):
                for name in ("install.log", "install.log.turns", "install.log.am"):
                    if os.path.exists(os.path.join(self.tmp, name)):
                        os.remove(os.path.join(self.tmp, name))
                self.ok(verb=verb, env=self.BACK)
                self.assertIn("adb answered: failed to connect to 'localhost:5555': Connection refused", self.log)
                self.assertIn("USB debugging looks off", self.log)
                self.assertIn("waiting for adb... ", self.log)
                self.assertIn("adb is back; device: localhost:5555", self.log)
                self.assertEqual(self.side("am"),
                                 ["termux start -a android.settings.APPLICATION_DEVELOPMENT_SETTINGS "
                                  "--activity-no-history"])
                guidance, rest = self.log.split("Open Developer options now?")
                self.assertIn('Scroll to the "Debugging" section, turn "USB debugging" on and confirm', guidance)
                self.assertIn("waits up to 2 minutes", guidance)
                self.assertTrue(self.installs()[0].startswith("localhost:5555 "))

    def test_declined_or_no_answer_stops_with_an_error(self):
        for verb in ("upgrade", "install"):
            for answers in ("n\n", ""):
                self.stops(verb=verb, answers=answers, env=self.OFF, asks=True,
                           says=["USB debugging looks off", "Nothing was downloaded or changed"])
        self.assertEqual(self.side("am"), [])

    def test_termux_comes_back_to_the_front(self):
        env = {**self.BACK, "PREFIX": "/data/data/com.termux/files/usr"}
        for front, warned in (("Starting: Intent { }", False), ("Error: Activity class does not exist.", True)):
            if os.path.exists(self.installlog + ".turns"):
                os.remove(self.installlog + ".turns")
            self.ok("--dry-run", env={**env, "FAKE_FRONT": front})
            self.assertIn("brings you back to Termux", self.log)
            self.assertEqual("couldn't bring Termux to the front" in self.log, warned)
        self.assertEqual(self.side("front"), ["am start -n com.termux/com.termux.app.TermuxActivity 2>&1"] * 2)

    def test_outside_termux_says_to_come_back(self):
        self.ok("--dry-run", env={**self.BACK, "PREFIX": "/usr"})
        self.assertIn("come back here when the switch is set", self.log)
        self.assertEqual(self.side("front"), [])

    def test_adbd_running_but_silent_asks_for_off_and_on(self):
        self.stops(env={**self.OFF, "FAKE_ADBD": "running"}, answers="n\n", asks=True,
                   says=['turn "USB debugging" off and on and confirm'])

    def test_wait_runs_out(self):
        with mock.patch.object(ad, "ADB_WAIT", 0.3):
            self.stops(verb="upgrade", env=self.OFF, asks=True, says=["waiting for adb", "ERROR: USB debugging looks off"])

    def test_settings_screen_falls_back_to_androids_am_then_to_words(self):
        self.ok("--dry-run", env={**self.BACK, "FAKE_AM_FAIL": "termux"})
        self.assertEqual([l.split()[0] for l in self.side("am")], ["termux", "system"])
        self.assertNotIn("open it by hand", self.log)
        os.remove(self.installlog + ".turns")
        self.ok("--dry-run", env={**self.BACK, "FAKE_AM_FAIL": "termux system"})
        self.assertIn("open it by hand", self.log)

    def test_rebooted_says_what_the_second_device_runs(self):
        self.stops(verb="upgrade", env={**self.OFF, "FAKE_PORT": ""}, says=["`adb tcpip 5555`", "after every reboot"])

    def test_unauthorized_waits_for_the_prompt_without_reconnecting(self):
        self.ok("--dry-run", env={**self.OFF, "FAKE_DEVICES": "localhost:5555=unauthorized;" * 3 + "localhost:5555"})
        self.assertIn('accept "Allow USB debugging?"', self.log)
        self.assertIn("adb is back", self.log)
        self.assertEqual(self.side("calls"), [])

    def test_offline_is_reset_once(self):
        reset = ["disconnect localhost:5555", "reconnect offline", "connect localhost:5555"]
        self.ok("--dry-run", env={**self.OFF, "FAKE_DEVICES": "localhost:5555=offline;localhost:5555"})
        self.assertEqual(self.side("calls"), reset)
        self.hub.api_hits = 0
        self.stops(env={**self.OFF, "FAKE_DEVICES": "localhost:5555=offline"}, says=["stays offline"])
        self.assertEqual(self.side("calls"), reset * 2)

    def test_causes_that_need_no_android(self):
        self.stops(env={"FAKE_DEVICES": "", "FAKE_ANSWER": "refused"}, says=["no online adb device (adb connect: refused)"])
        self.stops(env={**self.OFF, "FAKE_PORT": "4444"}, says=["adb listens on port 4444"])

    def test_unknown_app_is_reported_before_asking_for_adb(self):
        for verb in ("upgrade", "install"):
            self.stops(verb=verb, apps=("typo",), env=self.OFF, says=["no config"])

    def test_anchor_needs_the_device(self):
        with open(os.path.join(self.apps, "fx.toml"), "w") as f:
            f.write('patches = "o/p"\npackage = "com.example.app"\n')
        with contextlib.redirect_stderr(io.StringIO()) as err, mock.patch.dict(os.environ, {**self.env, **self.OFF}), \
                mock.patch.object(sys, "stdin", io.StringIO("")):
            self.assertEqual(apd.main(["anchor", "fx", "https://x/y", "--apps", self.apps, "--dir", self.cache]), 2)
        self.assertIn("USB debugging looks off", err.getvalue())

    def test_check_and_list_only_name_the_cause(self):
        for env, text in ((self.OFF, "USB debugging looks off"), ({**self.OFF, "FAKE_PORT": ""}, "after every reboot")):
            self.assertEqual(self.check("ex", env=env), 0, self.log)
            self.assertIn("installed state unknown: ", self.log)
            self.assertIn(text, self.log)
            self.ok(verb="list", env=env, answers="")
            self.assertIn(text, self.log)
            self.assertNotIn("[y/N]", self.log)
        self.assertEqual(self.side("am"), [])

    def test_countdown_on_a_terminal_redraws_one_line(self):
        class Tty(io.StringIO):
            def isatty(self):
                return True
        env = {**self.env, **self.OFF, "FAKE_DEVICES": ";;localhost:5555"}
        err = Tty()
        with mock.patch.dict(os.environ, env), mock.patch.object(ad.time, "sleep", lambda s: None), \
                contextlib.redirect_stderr(err):
            try:
                ad.Adb()
            except ad.NoDevice as e:
                self.assertEqual((e.cause, e.adb.wait().serial), ("debugging", "localhost:5555"))
        self.assertRegex(err.getvalue(), r"\r\x1b\[K  waiting for adb\.\.\. (2:00|1:59) left; Ctrl-C stops\r\x1b\[K")


class Releases(Base):
    def test_digest_required(self):
        self.hub.add("v3", self.v2, digest=False, published="2026-02-01T00:00:00Z")
        self.assertEqual(self.go("v3"), 4)
        self.ok("--dry-run")
        self.assertIn("skipping v3", self.log)
        self.assertIn("  v2: App-armv7.apk", self.log)

    def test_latest_newest_ignores_prerelease_and_draft(self):
        self.hub.add("v9", self.v2, prerelease=True, published="2026-09-01T00:00:00Z")
        self.hub.add("v8", self.v2, draft=True, published="2026-08-01T00:00:00Z")
        self.hub.add("v1", self.v1, published="2025-01-01T00:00:00Z")
        self.ok("--dry-run")
        self.assertIn("  v2: App-armv7.apk", self.log)

    def test_latest_run_number(self):
        self.config("run-number")
        self.hub.releases = []
        self.hub.add("a-run10", self.v2, prerelease=True, published="2025-01-01T00:00:00Z")
        self.hub.add("b-run9", self.v2, published="2026-09-01T00:00:00Z")
        self.ok("--dry-run")
        self.assertIn("  a-run10: App-armv7.apk", self.log)

    def test_tag_with_slash(self):
        self.hub.add("rel/1", self.v2)
        self.ok("rel/1")
        self.assertTrue(os.path.exists(os.path.join(self.cache, "ex", "rel%2F1", "App-armv7.apk")))

    def test_bad_inputs(self):
        self.assertEqual(self.go(".."), 2)
        self.assertEqual(self.go("nope"), 3)
        self.config(asset="*")
        self.hub.releases[0]["assets"].append(dict(self.hub.releases[0]["assets"][0], name="other.apk"))
        self.assertEqual(self.go("v2"), 2)
        self.assertIn("matches several assets", self.log)


class Private(Base):
    def setUp(self):
        super().setUp()
        self.hub.token = "tok123"
        self.config(private=True)

    def test_update_with_token(self):
        self.ok("v2", env={"GH_TOKEN": "tok123"})
        self.assertEqual(self.read(self.final), self.v2)
        self.assertEqual(len(self.installs()), 1)
        self.assertNotIn("tok123", self.log)
        self.assertTrue(self.hub.auth_seen)
        self.assertFalse([p for p, _ in self.hub.auth_seen if not p.startswith("/repos/")],
                         "the token must not reach the download host")

    def test_latest_with_token(self):
        self.ok("--dry-run", env={"APKDELTA_TOKEN": "tok123"})
        self.assertIn("  v2: App-armv7.apk", self.log)
        self.assertIn("token: from $APKDELTA_TOKEN", self.log)

    def test_no_token_is_a_preflight_error(self):
        self.assertEqual(self.go("--dry-run"), 2)
        self.assertIn("no GitHub token was found", self.log)

    def test_wrong_token(self):
        self.assertEqual(self.go("--dry-run", env={"GH_TOKEN": "nope"}), 3)
        self.assertIn("can't read this repo", self.log)
        self.assertNotIn("nope", self.log)

    def test_cached_tag_needs_no_token(self):
        self.ok("v2", "--no-install", env={"GH_TOKEN": "tok123"})
        self.hub.auth_seen.clear()
        self.ok("v2")
        self.assertIn("no network needed", self.log)
        self.assertEqual(self.hub.auth_seen, [])

    def test_public_repo_never_sends_a_token(self):
        self.hub.token = None
        self.config(private=False)
        self.ok("v2", env={"GH_TOKEN": "tok123"})
        self.assertEqual(self.hub.auth_seen, [])

    def test_private_must_be_boolean(self):
        self.config()
        with open(os.path.join(self.apps, "ex.toml"), "a") as f:
            f.write('private = "yes"\n')
        self.assertEqual(self.go("--dry-run"), 2)


class Network(Base):
    """What follows a failed request: offline, the server's trouble, a permanent answer."""

    def run_with(self, *args, online=(True,), **kw):
        """apd with online() answering from `online` (the last answer repeats). Records each pause's text."""
        answers, self.waits = list(online), []
        def pause(seconds, text, until=None, poll=1.0):
            self.waits.append((text, seconds))
            return bool(until) and any(until() for _ in range(int(seconds / poll)))
        with mock.patch.object(ad, "online", lambda: answers.pop(0) if len(answers) > 1 else answers[0]), \
                mock.patch.object(ad, "pause", pause):
            return self.go(*args, **kw)

    def test_offline_waits_without_using_tries(self):
        real, left = ad.urllib.request.urlopen, [20]
        def urlopen(*a, **k):
            if left[0]:
                left[0] -= 1
                raise ad.urllib.error.URLError(OSError(101, "Network is unreachable"))
            return real(*a, **k)
        with mock.patch.object(ad.urllib.request, "urlopen", urlopen):
            self.assertEqual(self.run_with(online=[False, False, True] * 20 + [True]), 0, self.log)
        self.assertEqual({t for t, _ in self.waits}, {"waiting for the network"})
        self.assertIn("this device is offline", self.log)
        self.assertIn("the network is back", self.log)
        self.assertEqual(self.read(self.final), self.v2)

    def test_offline_for_too_long_keeps_the_partial(self):
        self.hub.cut_after = 3_000_000
        self.assertEqual(self.run_with(online=[False]), 3, self.log)
        self.assertIn("still offline after 10 minutes", self.log)
        self.assertEqual(os.path.getsize(self.final + ".part"), 3_000_000 - 1)     # -1: redirect probe byte
        self.assertEqual(len(self.waits), 1)

    def test_server_trouble_is_retried_with_growing_waits(self):
        self.hub.script = {"repos": [(502, {})], "signed": [None, (503, {}), None, (500, {})]}
        self.assertEqual(self.run_with(), 0, self.log)
        self.assertEqual([t for t, _ in self.waits], ["retry 1 of 5", "retry 1 of 5", "retry 2 of 5"])
        self.assertTrue(1.5 <= self.waits[1][1] <= 2.5 and 3 <= self.waits[2][1] <= 5, self.waits)
        self.assertEqual(self.read(self.final), self.v2)

    def test_a_server_that_stays_down_is_given_up(self):
        self.hub.script = {"repos": [(503, {})] * 9}
        self.assertEqual(self.run_with(), 3, self.log)
        self.assertEqual(self.hub.script["repos"], [(503, {})] * 3)      # 6 tries
        self.assertIn("no success in 6 tries", self.log)

    def test_progress_starts_the_count_again(self):
        cuts = [n * 1_000_000 for n in range(1, 8)]                     # 7 broken connections, each after 1 MB more
        self.hub.cut_after = cuts.pop(0)
        failed = ad.Patience.failed
        def again(p, e, moved=False):
            self.hub.cut_after = cuts.pop(0) if cuts else None
            return failed(p, e, moved)
        with mock.patch.object(ad.Patience, "failed", again):
            self.assertEqual(self.run_with(), 0, self.log)
        self.assertEqual([t for t, _ in self.waits], ["retry 1 of 5"] * 7)
        self.assertEqual(self.read(self.final), self.v2)

    def test_permanent_answers_are_not_retried(self):
        for code in (401, 403, 404, 410):
            with self.subTest(code=code):
                self.hub.script = {"repos": [(code, {})] * 2}
                self.assertEqual(self.run_with(), 3, self.log)
                self.assertEqual((self.waits, len(self.hub.script["repos"])), ([], 1))
        self.hub.script = {"dl": [(404, {})]}
        self.assertEqual(self.run_with(), 3, self.log)
        self.assertIn("the file is gone from the release", self.log)
        self.assertEqual(self.waits, [])

    def test_an_expired_signed_url_is_replaced_at_once(self):
        self.hub.cut_after = 0
        remote = ad.Remote(self.hub.url + "/dl/v2/App-armv7.apk")
        remote.url = self.hub.url + "/signed/v2/App-armv7.apk"          # from an earlier request
        self.hub.cut_after, self.hub.script = None, {"signed": [(403, {})]}
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(remote.read(5, 10), self.v2[5:15])
        self.assertIn("the signed URL has expired", err.getvalue())

    def test_the_servers_own_wait_counts(self):
        self.hub.script = {"repos": [(429, {"Retry-After": "30"})]}
        self.assertEqual(self.run_with(), 0, self.log)
        self.assertEqual(self.waits, [("retry 1 of 5", 30.0)])
        reset = str(int(ad.time.time()) + 1800)
        self.hub.script = {"repos": [(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset})]}
        self.assertEqual(self.run_with(), 3, self.log)
        self.assertRegex(self.log, r"asks to wait until \d{4}-\d\d-\d\dT\d\d:\d\dZ")
        self.assertEqual(self.waits, [])

    def test_asked_wait_reads_dates(self):
        at = ad.email.utils.formatdate(ad.time.time() + 60, usegmt=True)
        self.assertAlmostEqual(ad.asked_wait({"Retry-After": at}), 60, delta=2)
        self.assertIsNone(ad.asked_wait({"Retry-After": "soon"}))
        self.assertIsNone(ad.asked_wait({}))

    def test_online_looks_up_a_route_only(self):
        class NoRoute:
            def __init__(self, *a): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def connect(self, a): raise OSError(101, "Network is unreachable")
        with mock.patch.object(ad.socket, "socket", NoRoute):
            self.assertFalse(ad.online())
        with mock.patch.object(NoRoute, "connect", lambda *a: None), mock.patch.object(ad.socket, "socket", NoRoute):
            self.assertTrue(ad.online())

    def test_pause_counts_down_on_one_line(self):
        class Terminal(io.StringIO):
            def isatty(self): return True
        with mock.patch.object(ad.time, "sleep", lambda s: None):
            with contextlib.redirect_stderr(Terminal()) as err:
                self.assertFalse(ad.pause(3, "retry 1 of 5"))
            self.assertEqual(err.getvalue().count("\r"), 4)
            self.assertNotIn("\n", err.getvalue())
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertTrue(ad.pause(600, "waiting for the network", lambda: True, 2.0))
            self.assertEqual(err.getvalue(), "  waiting for the network, up to 600 s\n")


class Resume(Base):
    def test_interrupted_full_download_resumes(self):
        self.hub.cut_after = 3_000_000
        self.assertEqual(self.go("--full"), 3)
        self.assertFalse(os.path.exists(self.state()), "a network failure is not a patch failure")
        have = os.path.getsize(self.final + ".part")
        self.hub.cut_after, self.hub.served = None, 0
        self.ok("--full")
        self.assertEqual(self.hub.served, len(self.v2) - have + 1, self.log)   # +1: redirect probe byte

    def test_ctrl_c_keeps_partial(self):
        self.make_part(self.v2[:1000])
        with mock.patch.object(ad, "download", side_effect=KeyboardInterrupt):
            self.assertEqual(self.go("--full"), 130)
        self.assertEqual(os.path.getsize(self.final + ".part"), 1000)

    def test_complete_good_partial_is_published(self):
        self.make_part(self.v2)
        self.ok("--full")
        self.assertEqual(self.hub.served, 0)
        self.assertEqual(self.read(self.final), self.v2)

    def test_complete_bad_partial_is_not_reused(self):
        for args in (("--full",), ()):
            self.make_part(bytes(len(self.v2)))
            self.ok(*args)
            self.assertEqual(self.read(self.final), self.v2, self.log)
            os.remove(self.final)
            self.assertFalse(os.path.exists(self.state()))

    def test_persistently_bad_asset_leaves_nothing_behind(self):
        self.hub.files["v2/App-armv7.apk"] = self.v2[:-1] + b"!"
        for _ in range(2):
            self.assertEqual(self.go("--full"), 4, self.log)
            self.assertIn("downloading from byte 0", self.log)
            self.assertFalse(os.path.exists(self.final + ".part"))
            self.assertFalse(os.path.exists(self.final))
        self.assertEqual(self.installs(), [])

    def test_partial_of_an_older_apd_resumes(self):
        self.make_part(self.v2[:3_000_000], seed=True)        # up to 0.13 a partial could hold bytes of the old APK
        self.ok()
        self.assertIn("resuming", self.log)
        self.assertEqual(self.read(self.final), self.v2)

    def test_stale_partials_are_overwritten(self):
        os.makedirs(os.path.dirname(self.final))
        with open(self.final + ".part", "wb") as f:          # no .part.json: unknown origin
            f.write(b"junk" * 100)
        self.ok()
        self.assertIn("another or unknown asset", self.log)
        self.assertEqual(self.read(self.final), self.v2)


R = dict(bw_Bps=200e3, rebuild_Bps=5e6, patch_Bps=7e6)
KB, MB = 1000, 1_000_000


class CostModel(unittest.TestCase):
    def test_release_patch_verdict(self):
        ok = lambda *a, **k: ad.release_patch_verdict(*a, dict(R, **k))[0]
        self.assertTrue(ok(3 * MB, 5 * MB, 5 * MB))
        self.assertFalse(ok(4 * MB, 5 * MB, 4900 * KB))        # what is left counts: under 1 MB saved
        self.assertTrue(ok(140 * MB, 151 * MB, 151 * MB))      # 11 MB count, although they are only 7%
        self.assertFalse(ok(3 * MB, 5 * MB, 5 * MB, bw_Bps=100e6))
        self.assertIn("save less than 1.0 MB", ad.release_patch_verdict(4 * MB, 5 * MB, 4900 * KB, R)[1])

    def test_patch_verdict(self):
        self.assertTrue(ad.patch_verdict(62 * MB, 137 * MB, R)[0])
        self.assertTrue(ad.patch_verdict(130 * MB, 137 * MB, R)[0])    # 7 MB: 70 s of link time for 27 s of rebuilding
        self.assertFalse(ad.patch_verdict(136_500 * KB, 137 * MB, R)[0])
        self.assertFalse(ad.patch_verdict(60 * MB, 137 * MB, dict(R, bw_Bps=100e6))[0])


class ProgressLine(unittest.TestCase):
    """Speed over a moving window and an ETA that counts down once a second (fake clock, no thread)."""

    def setUp(self):
        self.now = 100.0
        self.p = ad.Progress(10_000_000, "downloading", tty=False, clock=lambda: self.now)

    def feed(self, seconds, bps):
        for _ in range(seconds):
            self.now += 1
            self.p.done += bps
            self.p.speed(self.now)

    def test_steady_link_counts_down_one_second_per_tick(self):
        self.feed(5, 100_000)
        etas = []
        for _ in range(3):
            self.now += 1
            self.p.done += 100_000
            etas.append(self.p.line(self.now).rsplit("ETA ", 1)[1])
        self.assertEqual(etas, ["1m34s", "1m33s", "1m32s"])

    def test_speed_forgets_older_than_window(self):
        self.feed(20, 1_000_000 // 10)      # 0.1 MB/s for 20 s
        self.feed(12, 500_000)               # then 0.5 MB/s
        self.assertAlmostEqual(self.p.speed(self.now), 500_000, delta=50_000)

    def test_stall_is_shown(self):
        self.feed(3, 100_000)
        self.now += ad.Progress.WINDOW + 1   # nothing arrives for longer than the window
        self.assertIn("stalled", self.p.line(self.now))

    def test_done(self):
        self.p.done = self.p.total
        self.assertTrue(self.p.line(self.now + 1).endswith("ETA 0m00s"))


class RatesFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def fake(self, **kw):
        return type("X", (), dict(dict(body=[]), **kw))()

    def test_defaults_then_learned_average(self):
        with mock.patch.dict(os.environ, {"APKDELTA_RATES": ""}):
            r = ad.Rates(self.tmp)
            self.assertEqual(r.current()[0]["bw_Bps"], 200e3)
            r.learn(self.fake(body=[(1_000_000, 2.0), (100, 1.0)]))
            r2 = ad.Rates(self.tmp)
            self.assertEqual(r2.data["bw_Bps"], 500e3)           # first sample stored as is; small body ignored
            r2.learn(self.fake(body=[(1_000_000, 1.0)]))
            self.assertEqual(ad.Rates(self.tmp).data["bw_Bps"], 500e3 + 0.25 * 500e3)
            self.assertIn("utc", ad.read_json(os.path.join(self.tmp, "rates.json")))

    def test_pinned_values_win_and_are_not_learned(self):
        with mock.patch.dict(os.environ, {"APKDELTA_RATES": "bw_Bps=1e6,bogus=3"}):
            r = ad.Rates(self.tmp)
            r.learn(self.fake(body=[(1_000_000, 1.0)]))
            self.assertEqual(r.current()[0]["bw_Bps"], 1e6)
            self.assertNotIn("bw_Bps", ad.read_json(os.path.join(self.tmp, "rates.json")))


class Gate(Base):
    def test_run_stores_measured_rates(self):
        self.ok(env={"APKDELTA_RATES": "patch_Bps=7e6"})
        saved = ad.read_json(os.path.join(self.cache, "rates.json"))
        self.assertIn("bw_Bps", saved)
        self.assertNotIn("patch_Bps", saved)     # pinned


class SeedReads(Base):
    def test_unaligned_reads_and_streams(self):
        with mock.patch.dict(os.environ, self.env), contextlib.redirect_stderr(io.StringIO()):
            adb = ad.Adb()
            seed = ad.Seed("/data/app/x==/base.apk", adb)
            for start, n in ((0, 10), (65530, 20), (123457, 200_000), (len(self.v1) - 5, 5)):
                self.assertEqual(seed.read(start, n), self.v1[start:start + n])
                buf = bytearray()
                seed.stream(start, start + n, buf.extend)
                self.assertEqual(bytes(buf), self.v1[start:start + n])
            with self.assertRaises(ad.SeedFail):
                seed.read(len(self.v1) - 5, 6)          # past the end: short, not padded

    def test_older_rates_files_lose_what_no_longer_holds(self):
        os.makedirs(self.cache)
        with open(os.path.join(self.cache, "rates.json"), "w") as f:
            json.dump({"spawn_s": 0.93, "rebuild_Bps": 108000, "bw_Bps": 300000, "format": 2}, f)
        with mock.patch.dict(os.environ, {"APKDELTA_RATES": ""}):
            r = ad.Rates(self.cache)
        self.assertNotIn("spawn_s", r.data)
        self.assertNotIn("rebuild_Bps", r.data)      # measured while every entry was read over adb
        self.assertEqual(r.data["bw_Bps"], 300000)


class Check(Base):
    def setUp(self):
        super().setUp()
        self.hub.add("v1", self.v1, published="2025-12-01T00:00:00Z")
        self.hub.add("v2", self.v2, published="2026-01-01T00:00:00Z")
        self.shalog = os.path.join(self.tmp, "sha.log")
        self.env["FAKE_SHA_LOG"] = self.shalog

    def patch_app(self, *releases):
        """apps/fx.toml (patches) and staged releases (tag, size, target size)."""
        with open(os.path.join(self.apps, "fx.toml"), "w") as f:
            f.write('patches = "o/p"\npackage = "com.example.app"\n')
        for tag, n, full in releases:
            self.hub.add(tag, b"p" * n, name=f"{tag}.apkpatch.age")
            self.hub.releases[-1]["body"] = f"Patch for testing\ntarget-size: {full}\n"

    def test_update_found_names_installed_release(self):
        self.assertEqual(self.check("ex"), 100, self.log)
        self.assertEqual(self.out, "ex\n")
        self.assertIn("installed = release v1 (1 release behind)", self.log)
        self.assertIn("status    : update available", self.log)
        self.assertRegex(self.log, r"ex\s+update\s+1\.0 \(v1\)\s+v2\s+8\.0 MB\s+8\.0 MB\s+0%\s+full")
        self.assertFalse(os.path.exists(self.final))           # nothing downloaded or written
        self.assertFalse(os.path.exists(self.final + ".part"))
        self.assertEqual(self.installs(), [])

    def test_up_to_date_needs_no_range_request(self):
        self.assertEqual(self.check(env={"FAKE_INSTALLED": os.path.join(self.tmp, "v2.apk")}), 0, self.log)
        self.assertEqual(self.out, "")
        self.assertIn("status    : up to date", self.log)
        self.assertEqual(self.hub.served, 0)
        self.assertEqual(self.read(self.shalog), b"hashed\n")

    def test_hash_over_adb_without_sha256sum(self):
        env = {"FAKE_INSTALLED": os.path.join(self.tmp, "v2.apk"), "FAKE_NO_SHA256SUM": "1"}
        self.assertEqual(self.check("ex", env=env), 0, self.log)
        self.assertIn("hashing over adb instead", self.log)
        self.assertIn("status    : up to date", self.log)

    def test_unknown_installed_build_differs(self):
        self.hub.releases = [r for r in self.hub.releases if r["tag_name"] != "v1"]
        self.assertEqual(self.check("ex"), 100, self.log)
        self.assertIn("matches none of the 1 recent release(s)", self.log)
        self.assertFalse(os.path.exists(self.shalog))           # no release of that size: no hashing
        self.assertEqual(self.out, "ex\n")

    def test_not_installed_is_not_an_update(self):
        self.assertEqual(self.check("ex", env={"FAKE_INSTALLED": ""}), 0, self.log)
        self.assertIn("status    : not installed", self.log)
        self.assertIn("mode      : full download", self.log)

    def test_no_adb_device(self):
        self.assertEqual(self.check("ex", env={"FAKE_DEVICES": ""}), 0, self.log)
        self.assertIn("installed state unknown", self.log)
        self.assertIn("status    : unknown", self.log)

    def test_cached_latest_needs_no_download(self):
        self.ok("--no-install")
        served = self.hub.served
        self.assertEqual(self.check("ex"), 100, self.log)
        self.assertIn("cached: install needs no download", self.log)
        self.assertEqual(self.hub.served, served)

    def test_recorded_patch_failure_shows_full(self):
        os.makedirs(os.path.dirname(self.state()))
        ad.write_json(self.state(), {"delta_failed": {"utc": "2026-01-01T00:00:00Z", "tag": "v2", "reason": "x"}})
        self.assertEqual(self.check("ex"), 100, self.log)
        self.assertIn("a patch failed for this app", self.log)
        self.assertRegex(self.log, r"ex\s+update\s+1\.0 \(v1\)\s+v2\s+8\.0 MB\s+8\.0 MB\s+0%\s+full")

    def test_error_wins_over_updates_and_others_still_report(self):
        self.assertEqual(self.check("ex", "nope"), 2, self.log)
        self.assertEqual(self.out, "ex\n")
        self.assertIn("no config", self.log)

    def test_all_configured_apps_by_default(self):
        self.patch_app(("fx-7-to-9", 3000, 100_000))
        self.assertEqual(self.check(), 100, self.log)
        self.assertEqual(self.out, "ex\nfx\n")

    def test_patch_app_staged_update(self):
        self.patch_app(("fx-7-to-9", 30_000, 2_000_000))
        self.assertEqual(self.check("fx"), 100, self.log)
        self.assertIn("versionCode 7 -> 9", self.log)
        self.assertIn("run       : apd upgrade fx", self.log)
        self.assertIn("verdict   : patch saves", self.log)
        self.assertRegex(self.log, r"fx\s+update\s+1\.0 \(7\)\s+9\s+2\.0 MB\s+0\.0 MB\s+98%\s+patch")

    def test_patch_app_target_installed_is_current(self):
        self.patch_app(("fx-5-to-7", 3000, 100_000))
        self.assertEqual(self.check("fx"), 0, self.log)
        self.assertIn("status    : up to date", self.log)

    def test_patch_app_picks_the_patch_from_the_installed_build(self):
        self.patch_app(*((f"fx-{n}-to-9", 30_000 + n, 2_000_000) for n in (3, 5, 7, 8)), ("fx-5-to-7", 30_000, 2_000_000))
        self.assertEqual(self.check("fx"), 100, self.log)
        self.assertIn("(fx-7-to-9.apkpatch.age)", self.log)

    def test_patch_app_without_a_patch_from_the_installed_build(self):
        for staged in ("fx-3-to-5", "fx-5-to-9"):
            with self.subTest(staged=staged):
                self.hub.releases = [r for r in self.hub.releases if not r["tag_name"].startswith("fx-")]
                self.patch_app((staged, 3000, 100_000))
                self.assertEqual(self.check("fx"), 0, self.log)
                self.assertIn("asks CI for a patch from the installed build", self.log)
                self.assertRegex(self.log, r"fx\s+unknown\s+1\.0 \(7\)\s+\d\s+no patch from 7")

    def gh(self, *fail):
        """Stand-in for gh: records calls; a call whose words include one of `fail` answers with an error."""
        calls = []
        def run(*args):
            calls.append(args)
            return (1, "no network") if set(fail) & set(args) else (0, "")
        return calls, mock.patch.object(apd.ap, "gh", run)

    def test_upgrade_asks_for_a_patch(self):
        self.patch_app(("fx-3-to-5", 3000, 100_000))
        calls, gh = self.gh()
        with gh:
            self.ok(verb="upgrade", apps=("fx",), answers="n\n")
            self.assertEqual(calls, [])
            self.ok(verb="upgrade", apps=("fx",), answers="y\n")
        self.assertEqual([c[:2] for c in calls], [("workflow", "enable"), ("variable", "set"), ("workflow", "run")])
        self.assertEqual(json.loads(calls[1][-1]), {"versionCode": 7, "size": len(self.v1),
                                                    "sha256": hashlib.sha256(self.v1).hexdigest()})
        self.assertIn("then: apd upgrade fx", self.log)
        self.assertEqual(self.installs(), [])

    def test_a_request_that_fails_is_an_error(self):
        self.patch_app(("fx-3-to-5", 3000, 100_000))
        _, gh = self.gh("variable")
        with gh:
            self.assertEqual(self.go(verb="upgrade", apps=("fx",), answers="y\n"), 3, self.log)

    def test_report_after_an_install_is_only_a_hint(self):
        sha = hashlib.sha256(self.v1).hexdigest()
        with mock.patch.dict(os.environ, self.env), contextlib.redirect_stderr(io.StringIO()) as err:
            adb = ad.Adb()
            calls, gh = self.gh("variable")
            with gh:
                apd.ap.set_anchor(adb, PKG, "o/p", "fx", "https://x/y", sha, 7)
                with self.assertRaises(ad.Fail):                     # another build than the patch made
                    apd.ap.set_anchor(adb, PKG, "o/p", "fx", "https://x/y", "0" * 64, 7)
            self.assertEqual(len(calls), 1)
            calls, gh = self.gh()
            with gh:
                apd.ap.set_anchor(adb, PKG, "o/p", "fx", "https://x/y", sha, 7)
            self.assertEqual([c[0] for c in calls], ["variable"])    # no extra CI run
        self.assertIn("installed, but not reported to CI", err.getvalue())

    def test_patch_app_has_no_install_verb(self):
        self.patch_app()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = apd.main(["install", "fx", "--apps", self.apps, "--dir", self.cache])
        self.assertEqual(rc, 2)
        self.assertIn("apd upgrade fx", err.getvalue())

    def test_patch_config_rejects_release_keys(self):
        with open(os.path.join(self.apps, "fx.toml"), "w") as f:
            f.write('patches = "o/p"\npackage = "com.example.app"\nasset = "x.apk"\n')
        with self.assertRaises(ad.Fail):
            ad.load_config(self.apps, "fx")

    def test_verbs(self):
        with contextlib.redirect_stderr(io.StringIO()):
            for bad in (["ex"], ["install", "ex", "v2", "more"], ["install"], ["check", "--dry-run"], ["update"],
                        ["apply", "x.apkpatch"]):
                with self.assertRaises(SystemExit):
                    apd.parse_args(bad)
        self.assertEqual(apd.parse_args(["check", "ex", "fx"]).names, ["ex", "fx"])
        self.assertEqual(apd.parse_args(["upgrade"]).names, [])
        for typed, full in (("c", "check"), ("u", "upgrade"), ("up", "upgrade"), ("i", "install"), ("a", "anchor")):
            self.assertEqual(apd.parse_args([typed, "x", "y"][:3 if full == "anchor" else 2]).cmd, full)
        self.assertTrue(apd.is_patch_file("./x.apkpatch") and apd.is_patch_file("p.apkpatch.age"))
        self.assertFalse(apd.is_patch_file("filen"))
        a = apd.parse_args(["install", "ex", "v2", "--dry-run"])
        self.assertEqual((a.app, a.tag, a.dry_run, a.full), ("ex", "v2", True, False))

    def test_app_named_like_a_verb(self):
        os.rename(os.path.join(self.apps, "ex.toml"), os.path.join(self.apps, "check.toml"))
        self.assertEqual(self.check("check"), 100, self.log)
        self.assertEqual(self.out, "check\n")


class ListVerb(Base):
    """apd list: the configured apps, what is installed and cached; no network, no prompts."""

    def run_list(self, *names, env=None, verb="list"):
        out, err = io.StringIO(), io.StringIO()
        argv = [verb, *names, "--dir", self.cache, "--apps", self.apps, "--api", "http://127.0.0.1:9"]
        which = ad.shutil.which
        no_gh = lambda name, *a, **k: None if name == "gh" else which(name, *a, **k)
        with mock.patch.dict(os.environ, {**self.env, **(env or {})}), \
                mock.patch.object(sys, "stdin", io.StringIO("")), \
                mock.patch.object(ad.shutil, "which", no_gh), \
                mock.patch.object(ad.time, "sleep", lambda s: None), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            os.environ.pop("ANDROID_SERIAL", None)
            rc = apd.main(argv)
        self.out, self.log = out.getvalue(), err.getvalue()
        self.assertNotIn("[y/N]", self.log)
        return rc

    def add_patch_app(self):
        with open(os.path.join(self.apps, "fx.toml"), "w") as f:
            f.write('patches = "o/p"\npackage = "com.example.app"\n')

    def test_lists_apps_with_installed_build_and_uses_no_network(self):
        self.add_patch_app()
        self.assertEqual(self.run_list(), 0, self.log)       # the API address is closed: any request would fail
        self.assertEqual(self.out, "ex\nfx\n")
        self.assertRegex(self.log, r"ex\s+release\s+o/r\s+1\.0 \(7\)\s+-")
        self.assertRegex(self.log, r"fx\s+patch\s+o/p\s+1\.0 \(7\)")
        self.assertEqual(self.installs(), [])

    def test_aliases_and_names(self):
        self.add_patch_app()
        for verb in ("l", "ls"):
            self.assertEqual(self.run_list("fx", verb=verb), 0, self.log)
            self.assertEqual(self.out, "fx\n")
            self.assertIn(f"apd {apd.APP_VERSION}", self.log)
            self.assertIn("  list  ", self.log)           # the log shows the full verb

    def test_cached_tags_counted_only_when_verified(self):
        for tag, ok in (("v1", True), ("v2", True), ("v3", False)):
            d = os.path.join(self.cache, "ex", tag)
            os.makedirs(d)
            open(os.path.join(d, "App-armv7.apk"), "w").close()
            if ok:
                open(os.path.join(d, "App-armv7.apk.sha256"), "w").close()
        self.assertEqual(self.run_list("ex"), 0, self.log)
        self.assertRegex(self.log, r"ex\s+release\s+o/r\s+1\.0 \(7\)\s+2 tags")

    def test_not_installed_and_no_device(self):
        self.assertEqual(self.run_list("ex", env={"FAKE_INSTALLED": ""}), 0, self.log)
        self.assertRegex(self.log, r"ex\s+release\s+o/r\s+-\s+-")
        self.assertEqual(self.run_list("ex", env={"PATH": "/nonexistent"}), 0, self.log)
        self.assertRegex(self.log, r"ex\s+release\s+o/r\s+\?")

    def test_broken_config_is_a_row_and_exit_2(self):
        with open(os.path.join(self.apps, "bad.toml"), "w") as f:
            f.write('repo = "o/r"\nbogus = 1\n')
        self.assertEqual(self.run_list(), 2, self.log)
        self.assertEqual(self.out, "ex\n")                  # only the usable apps on stdout
        self.assertRegex(self.log, r"bad\s+\?\s+.*unknown key")

    def test_unknown_app_and_empty_config(self):
        self.assertEqual(self.run_list("nope"), 2, self.log)
        shutil.rmtree(self.apps)
        os.makedirs(self.apps)
        self.assertEqual(self.run_list(), 2, self.log)
        self.assertIn("no configured apps", self.log)


class Update(Base):
    """apd upgrade: survey every app, one confirmation for the batch (menu, or [y/N] for named apps),
    then a cleanup prompt."""

    def setUp(self):
        super().setUp()
        self.hub.add("v1", self.v1, published="2025-12-01T00:00:00Z")
        self.hub.add("v2", self.v2, published="2026-01-01T00:00:00Z")
        shutil.copy(os.path.join(self.apps, "ex.toml"), os.path.join(self.apps, "ex2.toml"))

    def test_menu_enter_installs_each(self):
        self.ok(verb="upgrade", apps=(), answers="\n")
        self.assertNotIn("[y/N]", self.log)
        self.assertIn("Upgrade which?", self.log)
        final2 = os.path.join(self.cache, "ex2", "v2", "App-armv7.apk")
        self.assertEqual(self.installs(), [f"emulator-5554 -r {self.final}", f"emulator-5554 -r {final2}"])
        self.assertEqual(self.out.split(), [self.final, final2])

    def test_named_apps_get_y_n(self):
        self.ok(verb="upgrade", apps=("ex", "ex2"), answers="y\n")
        self.assertIn("Upgrade these 2 apps?", self.log)
        self.assertEqual(len(self.installs()), 2)

    def test_menu_selects_numbers_ranges_and_exclusions(self):
        final2 = os.path.join(self.cache, "ex2", "v2", "App-armv7.apk")
        for answer, want in (("2", [final2]), ("^1", [final2]), ("1-1", [self.final]), ("bogus\n1,2", [self.final, final2])):
            with self.subTest(answer=answer):
                for d in ("ex", "ex2"):
                    shutil.rmtree(os.path.join(self.cache, d), ignore_errors=True)
                open(self.installlog, "w").close()
                self.ok(verb="upgrade", apps=(), answers=answer + "\nn\n")
                self.assertEqual(self.installs(), [f"emulator-5554 -r {f}" for f in want])

    def test_upgrade_reopens_only_a_running_app(self):
        self.ok(verb="upgrade", apps=("ex",), answers="y\nn\n", env={"FAKE_RUNNING": "1"})
        self.assertEqual(self.opens(), [f"open {PKG}"])
        open(self.installlog, "w").close()
        for d in ("ex",):
            shutil.rmtree(os.path.join(self.cache, d), ignore_errors=True)
        self.ok("--no-open", verb="upgrade", apps=("ex",), answers="y\nn\n", env={"FAKE_RUNNING": "1"})
        self.assertEqual(self.opens(), [])

    def test_menu_none_changes_nothing(self):
        for answer in ("n\n", "", "x\ny\nz\n"):
            with self.subTest(answer=answer):
                self.ok(verb="upgrade", apps=(), answers=answer)
                self.assertEqual(self.installs(), [])
                self.assertIn("nothing chosen", self.log)

    def test_parse_selection(self):
        ps = apd.parse_selection
        self.assertEqual(ps("1 3", 3), [0, 2])
        self.assertEqual(ps("2-3", 3), [1, 2])
        self.assertEqual(ps("^2", 3), [0, 2])
        self.assertEqual(ps("1,2", 2), [0, 1])
        for bad in ("0", "4", "1 ^2", "3-1", "a", "1-", ""):
            self.assertIsNone(ps(bad, 3), bad)

    def test_declined_batch_changes_nothing(self):
        self.ok(verb="upgrade", answers="n\n")
        self.assertEqual(self.installs(), [])
        self.assertFalse(os.path.exists(self.final))

    def test_dry_run_asks_nothing(self):
        self.ok("--dry-run", verb="upgrade", answers="")
        self.assertNotIn("[y/N]", self.log)
        self.assertIn("--dry-run: stopping", self.log)

    def test_up_to_date_has_nothing_to_do(self):
        self.ok(verb="upgrade", answers="", env={"FAKE_INSTALLED": os.path.join(self.tmp, "v2.apk")})
        self.assertIn("nothing to do", self.log)
        self.assertEqual(self.installs(), [])

    def test_not_installed_is_left_to_install(self):
        self.ok(verb="upgrade", answers="", env={"FAKE_INSTALLED": ""})
        self.assertIn("apd install ex", self.log)
        self.assertEqual(self.installs(), [])

    def test_one_failure_does_not_stop_the_batch(self):
        with open(os.path.join(self.apps, "ex2.toml"), "a") as f:
            f.write("bogus = 1\n")
        rc = self.go(verb="upgrade", apps=(), answers="\n")
        self.assertEqual(rc, 2, self.log)
        self.assertEqual(self.installs(), [f"emulator-5554 -r {self.final}"])
        self.assertNotIn("[y/N]", self.log)
        self.assertEqual(self.out.strip(), self.final)

    def test_cleanup_prompt_covers_every_app(self):
        for app in ("ex", "ex2"):
            d = os.path.join(self.cache, app, "v0")
            os.makedirs(d)
            with open(os.path.join(d, "App-armv7.apk"), "wb") as f:
                f.write(b"old")
            os.utime(os.path.join(d, "App-armv7.apk"), (1, 1))
        self.ok(verb="upgrade", apps=(), answers="\ny\n")
        self.assertEqual(self.log.count("[y/N]"), 1)            # the menu, then this cleanup prompt
        self.assertIn("Delete these older cached and used files", self.log)
        for app in ("ex", "ex2"):
            self.assertFalse(os.path.exists(os.path.join(self.cache, app, "v0")))

    def test_patch_app_without_gh_or_patch_is_reported(self):
        with open(os.path.join(self.apps, "fx.toml"), "w") as f:
            f.write('patches = "o/p"\npackage = "com.example.app"\n')
        self.ok(verb="upgrade", apps=("fx",), answers="")
        self.assertIn("nothing staged", self.log)
        self.assertEqual(self.installs(), [])

    @unittest.skipUnless(shutil.which("zstd"), "zstd CLI needed")
    def test_patch_app_full_update(self):
        self.patch_update()
        self.assertIn("read over adb, entry by entry", self.log)

    @unittest.skipUnless(shutil.which("zstd"), "zstd CLI needed")
    def test_patch_app_reads_the_installed_apk_directly(self):
        base = os.path.join(self.tmp, "base.apk")
        shutil.copy(os.path.join(self.tmp, "v1.apk"), base)
        self.patch_update({"FAKE_BASE": base})
        self.assertIn("source: read directly", self.log)
        self.assertFalse(os.path.exists(self.installlog + ".reads"))     # not one entry over adb

    def patch_update(self, env=None):
        sys.path.insert(0, os.path.join(ROOT, "patchgen"))
        import mkpatch
        with open(os.path.join(self.apps, "fx.toml"), "w") as f:
            f.write('patches = "o/p"\npackage = "com.example.app"\n')
        patch = os.path.join(self.tmp, "fx-7-to-9.apkpatch")
        fp = hashlib.sha256(self.cert).hexdigest()
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.dict(os.environ, {"APKPATCH_ALLOW_ANY_ZLIB": "1"}):
            mkpatch.make(os.path.join(self.tmp, "v1.apk"), os.path.join(self.tmp, "v2.apk"), patch, "fx",
                         self.hub.url + "/dl/v2/App-armv7.apk", "b9", 7, 9, fp, PKG, level="-3")
        self.hub.add("fx-7-to-9", self.read(patch), name="fx-7-to-9.apkpatch")
        self.hub.releases[-1]["body"] = f"target-size: {len(self.v2)}\n"
        anchors = []
        with mock.patch.object(apd.ap, "keepalive", lambda *a: None), \
                mock.patch.object(apd.ap, "set_anchor", lambda *a: anchors.append(a)), \
                mock.patch.dict(os.environ, {"APKPATCH_ALLOW_ANY_ZLIB": "1"}):
            self.ok("--open", "--patches", os.path.join(self.tmp, "patches"), verb="upgrade", apps=("fx",), answers="y\nn\n",
                    env=env or {})
        built = os.path.join(self.cache, "fx", "b9", "App-armv7.apk")
        self.assertEqual(self.read(built), self.v2)
        self.assertEqual(self.installs(), [f"emulator-5554 -r {built}"])
        self.assertEqual(self.opens(), [f"open {PKG}"])        # --open reaches the patches install too
        self.assertEqual(len(anchors), 1)
        self.assertEqual(anchors[0][2:5], ("o/p", "fx", self.hub.url + "/dl/v2/App-armv7.apk"))
        self.assertEqual(self.log.count("[y/N]"), 2)          # the batch, then the leftover patch files
        self.assertTrue(os.path.exists(built))                  # cleanup declined


if __name__ == "__main__":
    unittest.main()
