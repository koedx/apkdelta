"""Release patches: the bspatch format, apd's use of them, and the CI maker. No device or network needed."""
import bz2, contextlib, hashlib, io, json, os, shutil, struct, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "patchgen")]
import bspatch  # noqa: E402
import release_patches as rp  # noqa: E402
import test_apkdelta as base  # noqa: E402
ad = base.ad


def num(v):
    return struct.pack("<Q", v if v >= 0 else (-v) | 1 << 63)


def streams(old, new):
    """A valid (not small) bsdiff: diff the common length, with a detour through a backward seek."""
    n = min(len(old), len(new))
    half = n // 2
    sub = lambda a, b: bytes((x - y) & 255 for x, y in zip(a, b))
    ctrl = (num(half) + num(0) + num(-half)) + (num(half) + num(len(new) - 2 * half) + num(0))
    return ctrl, sub(new[:half], old[:half]) + sub(new[half:2 * half], old[:half]), new[2 * half:]


def side(b):
    return dict(sha256=hashlib.sha256(b).hexdigest(), size=len(b))


def write_patch(path, old, new, **kw):
    bspatch.write(path, *streams(old, new), kw.get("source", side(old)), kw.get("target", side(new)))


class Codec(unittest.TestCase):
    def setUp(self):
        import random, tempfile
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        rnd = random.Random(3)
        self.old = rnd.randbytes(2_500_001)
        self.new = rnd.randbytes(3_000_003)
        for n, b in (("old", self.old), ("new", self.new)):
            with open(self.p(n), "wb") as f:
                f.write(b)

    def p(self, n):
        return os.path.join(self.tmp, n)

    def rebuilt(self):
        with open(self.p("out"), "rb") as f:
            return f.read()

    def test_round_trip_and_progress(self):
        write_patch(self.p("x"), self.old, self.new)
        seen = []
        man = bspatch.apply(self.p("x"), self.p("old"), self.p("out"), seen.append)
        self.assertEqual(self.rebuilt(), self.new)
        self.assertEqual((sum(seen), man["format"]), (len(self.new), 2))

    def test_many_small_steps(self):
        ctrl = b"".join(num(3) + num(1) + num(-3 if i % 2 else 5) for i in range(20_000))
        diff, extra = os.urandom(60_000), os.urandom(20_000)
        pos, out = 0, bytearray()
        for i in range(20_000):
            out += bytes((a + b) & 255 for a, b in zip(self.old[pos:pos + 3], diff[3 * i:3 * i + 3]))
            out.append(extra[i])
            pos += 3 + (-3 if i % 2 else 5)
        bspatch.write(self.p("x"), ctrl, diff, extra, side(self.old), side(bytes(out)))
        bspatch.apply(self.p("x"), self.p("old"), self.p("out"))
        self.assertEqual(self.rebuilt(), out)

    def test_samples_shared_with_softfog_core(self):
        """tests/samples/: SoftFog Core's ApkPatch.kt runs the same files (make_samples.py)."""
        samples = os.path.join(HERE, "samples")
        with open(os.path.join(samples, "samples.json")) as f:
            wanted = json.load(f)
        self.assertGreaterEqual(len(wanted), 9)
        for w in wanted:
            with self.subTest(w["patch"], note=w["note"]):
                args = os.path.join(samples, w["patch"]), os.path.join(samples, "old.bin"), self.p("out")
                if w["ok"]:
                    bspatch.apply(*args)
                    got = self.rebuilt()
                    self.assertEqual((hashlib.sha256(got).hexdigest(), len(got)), (w["target"]["sha256"], w["target"]["size"]))
                else:
                    with self.assertRaises(bspatch.PatchError):
                        bspatch.apply(*args)

    @unittest.skipUnless(shutil.which("bsdiff"), "bsdiff not installed")
    def test_real_bsdiff(self):
        new = self.old[:900_000] + b"inserted" * 100 + self.old[850_000:] + os.urandom(50_000)
        with open(self.p("new"), "wb") as f:
            f.write(new)
        rp.subprocess.run(["bsdiff", self.p("old"), self.p("new"), self.p("raw")], check=True)
        with open(self.p("raw"), "rb") as f:
            c, d, e, size = bspatch.read_bsdiff40(f.read())
        self.assertEqual(size, len(new))
        bspatch.write(self.p("x"), c, d, e, side(self.old), side(new))
        bspatch.apply(self.p("x"), self.p("old"), self.p("out"))
        self.assertEqual(self.rebuilt(), new)
        self.assertLess(os.path.getsize(self.p("x")), 80_000)

    def test_bsdiff40_header(self):
        c, d, e = (bz2.compress(x) for x in (b"c" * 24, b"dd", b"eee"))
        raw = b"BSDIFF40" + struct.pack("<qqq", len(c), len(d), 9) + c + d + e
        self.assertEqual(bspatch.read_bsdiff40(raw), (b"c" * 24, b"dd", b"eee", 9))
        with self.assertRaises(bspatch.PatchError):
            bspatch.read_bsdiff40(b"ENDSLEY/" + raw[8:])

    def bad(self, text, ctrl=None, diff=None, extra=None, **kw):
        c, d, e = streams(self.old, self.new)
        bspatch.write(self.p("x"), c if ctrl is None else ctrl, d if diff is None else diff,
                      e if extra is None else extra, kw.get("source", side(self.old)), kw.get("target", side(self.new)))
        with self.assertRaisesRegex(bspatch.PatchError, text):
            bspatch.apply(self.p("x"), self.p("old"), self.p("out"))

    def test_bad_patches_are_refused(self):
        self.bad("source file has", source=dict(side(self.old), size=5))
        self.bad("does not match the target", target=dict(side(self.new), sha256="0" * 64))
        self.bad("bad source", source=dict(sha256="zz", size=5))
        self.bad("ctrl stream is too short", ctrl=b"")
        self.bad("diff stream is too short", diff=b"abc")
        self.bad("extra stream is too short", extra=b"")
        self.bad("bad control data", ctrl=num(-5) + num(0) + num(0))
        self.bad("bad control data", ctrl=num(0) * 3)
        self.bad("bad control data", ctrl=num(1) + num(1 << 40) + num(0))
        self.bad("outside the source", ctrl=num(10) + num(0) + num(-50) + num(10) + num(0) + num(0))

    def test_damaged_file(self):
        write_patch(self.p("x"), self.old, self.new)
        size = os.path.getsize(self.p("x"))
        for cut in (0, 100, 700, size // 2):
            with open(self.p("x"), "rb") as f, open(self.p("y"), "wb") as g:
                g.write(f.read(cut))
            with self.assertRaises(bspatch.PatchError, msg=f"cut at {cut}"):
                bspatch.apply(self.p("y"), self.p("old"), self.p("out"))
        with open(self.p("x"), "r+b") as f:
            f.seek(size // 2)
            f.write(b"\0" * 64)
        with self.assertRaises(bspatch.PatchError):
            bspatch.apply(self.p("x"), self.p("old"), self.p("out"))

    def test_name(self):
        sha = "6398cfdf9f12c2605edfc16496f664dcc22bf27e5c6c652e17aa4ee73291528c"
        name = bspatch.patch_name("Filen-armv7.apk", sha)
        self.assertEqual(name, "Filen-armv7.from-6398cfdf9f12c260.apkpatch")
        rel = dict(assets=[dict(name=name, digest="sha256:" + sha), dict(name="Other.from-6398cfdf9f12c260.apkpatch")])
        self.assertEqual([p["src"] for p in ad.patch_assets(rel, dict(name="Filen-armv7.apk"))], [sha[:16]])


class ReleasePatch(base.Base):
    """apd with a release that carries patches. v1 is installed, v2 is the release."""

    def setUp(self):
        super().setUp()
        import random
        rnd = random.Random(9)          # every large entry changes, so a range delta is not worth it
        entries = [("classes.dex", rnd.randbytes(900_000)), ("lib/a.so", rnd.randbytes(3_000_000))]
        tweak = lambda b: bytes((x + (i % 1000 == 0)) & 255 for i, x in enumerate(b))
        self.v1 = base.make_apk(os.path.join(self.tmp, "v1.apk"), entries, self.cert)
        self.v2 = base.make_apk(os.path.join(self.tmp, "v2.apk"), [(n, tweak(b)) for n, b in entries], self.cert)
        self.hub.add("v2", self.v2)
        self.attach()
        self.patch = os.path.join(os.path.dirname(self.final), self.pname)

    def attach(self, digest=True, data=None, old=None):
        path = os.path.join(self.tmp, "p")
        n = len(self.v2)
        old = old or self.v1
        ctrl = num(n) + num(0) + num(0)
        diff = bytes((x - y) & 255 for x, y in zip(self.v2, old))
        bspatch.write(path, ctrl, diff, b"", side(old), side(self.v2))
        data = data or self.read(path)
        self.pname = bspatch.patch_name("App-armv7.apk", hashlib.sha256(self.v1).hexdigest())
        key = f"v2/{self.pname}"
        self.hub.files[key] = data
        rel = next(r for r in self.hub.releases if r["tag_name"] == "v2")
        rel["assets"] = rel["assets"][:1] + [dict(
            name=self.pname, size=len(data), browser_download_url=f"{self.hub.url}/dl/{key}",
            url=f"{self.hub.url}/repos/o/r/releases/assets/{key}",
            digest="sha256:" + hashlib.sha256(data).hexdigest() if digest else None)]

    def assertUpdated(self):
        self.assertEqual(self.read(self.final), self.v2)
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.final))), ["App-armv7.apk", "App-armv7.apk.sha256"])

    def test_upgrade_uses_the_patch(self):
        self.ok(verb="upgrade", answers="y\n")
        self.assertIn("mode      : patch", self.log)
        self.assertIn("copied over adb", self.log)
        self.assertUpdated()
        self.assertEqual(len(self.installs()), 1)
        self.assertLess(self.hub.served, len(self.v2) // 5)
        self.assertEqual(ad.cached_apk(os.path.join(self.cache, "ex"), "v2", "App-*.apk")["size"], len(self.v2))

    def test_reads_the_installed_apk_directly(self):
        info = ad.installed_info
        real = lambda adb, pkg: dict(info(adb, pkg), path=os.path.join(self.tmp, "v1.apk"))
        with mock.patch.object(ad, "installed_info", real):
            self.ok(verb="upgrade")
        self.assertIn("read directly", self.log)
        self.assertUpdated()

    def test_check_reports_the_patch(self):
        self.assertEqual(self.check(), 100, self.log)
        self.assertRegex(self.log, r"ex +differs .* patch\n")
        self.assertEqual(self.hub.served, 0)         # no range delta is planned when a patch fits
        self.assertFalse(os.path.exists(self.final))

    def test_other_installed_build_ignores_the_patch(self):
        with open(os.path.join(self.tmp, "v1.apk"), "ab") as f:
            f.write(b"\0")
        self.ok()
        self.assertIn("none of the release's 1 is made from the installed build", self.log)
        self.assertNotIn("mode      : patch", self.log)
        self.assertUpdated()

    def test_patch_without_digest_is_ignored(self):
        self.attach(digest=False)
        self.ok()
        self.assertNotIn("patch     :", self.log)
        self.assertUpdated()

    def test_full_flag_and_fast_link(self):
        self.ok("--full", "--dry-run")
        self.assertIn("full download (--full)", self.log)
        fast = {"APKDELTA_RATES": "rtt_s=0.01,bw_Bps=90000000,seed_Bps=20000000,spawn_s=0.3,patch_Bps=1000000"}
        self.ok("--dry-run", env=fast)
        self.assertIn("patch not used", self.log)
        self.ok("--dry-run", "--delta", env=fast)
        self.assertIn("mode      : patch", self.log)

    def test_bad_patch_falls_back_and_is_remembered(self):
        self.attach(old=self.v2)                     # its manifest names another source
        self.ok()
        self.assertIn("the patch failed", self.log)
        self.assertUpdated()
        self.assertIn("release patch failed", self.read(self.state()).decode())
        shutil.rmtree(os.path.dirname(self.final))
        self.ok("--dry-run")
        self.assertIn("mode      : full download", self.log)
        self.attach()
        self.ok("--delta")                           # a retry that works clears the record
        self.assertIn("mode      : patch", self.log)
        self.assertFalse(os.path.exists(self.state()))

    def test_failed_patch_plans_a_range_delta(self):
        import random
        rnd = random.Random(4)
        lib = rnd.randbytes(5_000_000)
        make = lambda n: base.make_apk(os.path.join(self.tmp, n), [("a.dex", rnd.randbytes(200_000)), ("b.so", lib)],
                                       self.cert)
        self.v1, self.v2 = make("v1.apk"), make("v2.apk")
        self.hub.add("v2", self.v2)
        self.attach(data=os.urandom(50_000))
        self.ok()
        self.assertIn("the patch failed", self.log)
        self.assertIn("mode      : range delta", self.log)
        self.assertLess(self.hub.served, 600_000)
        self.assertUpdated()
        self.assertIn("release patch failed", self.read(self.state()).decode())

    def test_garbage_patch_falls_back(self):
        self.attach(data=os.urandom(50_000))
        self.ok()
        self.assertIn("unreadable patch", self.log)
        self.assertUpdated()

    def test_interrupted_patch_download_resumes(self):
        self.attach()
        size = len(self.hub.files[f"v2/{self.pname}"])
        planning = 0
        self.ok("--dry-run")
        planning = self.hub.served
        self.hub.served, self.hub.cut_after = 0, planning + size // 2
        self.assertEqual(self.go(), 3, self.log)
        self.assertGreater(os.path.getsize(self.patch + ".part"), 0)
        self.assertFalse(os.path.exists(self.state()))
        self.hub.cut_after, self.hub.served = None, 0
        self.ok()
        self.assertUpdated()

    def test_partial_full_download_is_replaced(self):
        self.make_part(self.v2[:1000])
        self.ok()
        self.assertIn("mode      : patch", self.log)
        self.assertUpdated()

    def test_too_little_space(self):
        need = 2 * len(self.v2) + ad.MARGIN
        usage = shutil.disk_usage(self.tmp)
        with mock.patch.object(ad.shutil, "disk_usage", lambda p: usage._replace(free=need)):
            self.ok("--dry-run")
        self.assertIn("patch not used: it needs", self.log)
        self.assertIn("mode      : full download", self.log)

    def test_private_repo(self):
        self.config(private=True)
        self.hub.token = "s3cret"
        self.ok(env={"GH_TOKEN": "s3cret"})
        self.assertIn("mode      : patch", self.log)
        self.assertUpdated()
        self.assertTrue(all(p.startswith("/repos/") for p, _ in self.hub.auth_seen))

    def test_installing_the_file_by_hand_explains(self):
        path = os.path.join(self.tmp, "x.apkpatch")
        with open(path, "wb") as f:
            f.write(self.hub.files[f"v2/{self.pname}"])
        self.assertEqual(self.go(apps=(path,)), 2)
        self.assertRegex(self.log, "release patch|zstd not found")


FAKE_GH = r'''#!/usr/bin/env python3
import os, shutil, sys
a, root = sys.argv[1:], os.environ["FAKE_ASSETS"]
opt = lambda k: a[a.index(k) + 1]
assert a[0] == "release"
if a[1] == "download": shutil.copy(os.path.join(root, a[2], opt("--pattern")), opt("--dir"))
elif a[1] == "upload":
    shutil.copy(a[3], os.path.join(root, a[2]))
    open(os.path.join(root, "uploads"), "a").write(a[2] + " " + os.path.basename(a[3]) + "\n")
else: sys.exit("unexpected gh " + " ".join(a))
'''


@unittest.skipUnless(shutil.which("bsdiff"), "bsdiff not installed")
class Maker(base.Base):
    def setUp(self):
        super().setUp()
        self.assets = os.path.join(self.tmp, "assets")
        gh = os.path.join(self.tmp, "bin", "gh")
        with open(gh, "w") as f:
            f.write(FAKE_GH)
        os.chmod(gh, 0o755)
        self.hub.releases = []
        unsigned = base.make_apk(os.path.join(self.tmp, "u.apk"), [("lib/a.so", b"1" * 5000)])
        for tag, data in (("a-run5", unsigned), ("b-run8", self.v1), ("c-run9", self.v2), ("d-run10", self.v2 + b"")):
            self.put(tag, data)

    def put(self, tag, data):
        self.hub.add(tag, data)
        os.makedirs(os.path.join(self.assets, tag), exist_ok=True)
        with open(os.path.join(self.assets, tag, "App-armv7.apk"), "wb") as f:
            f.write(data)

    def make(self, *args):
        out = io.StringIO()
        env = dict(self.env, FAKE_ASSETS=self.assets, GH_TOKEN="t")
        with mock.patch.dict(os.environ, env), mock.patch.object(rp, "API", self.hub.url), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            os.environ.pop("GITHUB_STEP_SUMMARY", None)
            rc = rp.main(["--repo", "o/r", "--asset", "App-*.apk", "--work", os.path.join(self.tmp, "w"), *args])
        self.log = out.getvalue()
        log = os.path.join(self.assets, "uploads")
        return rc, (self.read(log).decode().split("\n")[:-1] if os.path.exists(log) else [])

    def test_automatic_sources(self):
        rc, up = self.make("--to", "c-run9")
        name = bspatch.patch_name("App-armv7.apk", hashlib.sha256(self.v1).hexdigest())
        self.assertEqual((rc, up), (0, [f"c-run9 {name}"]), self.log)
        self.assertIn("a-run5: skipped, signed with another certificate", self.log)
        out = os.path.join(self.tmp, "out")
        bspatch.apply(os.path.join(self.assets, "c-run9", name), os.path.join(self.tmp, "v1.apk"), out)
        self.assertEqual(self.read(out), self.v2)

    def test_newest_by_default_and_same_apk_skipped(self):
        rc, up = self.make("--count", "1")
        self.assertEqual((rc, up), (0, []), self.log)
        self.assertIn("target d-run10", self.log)
        self.assertIn("c-run9: skipped, the same APK", self.log)

    def test_asked_source(self):
        self.assertEqual(self.make("--from", "a-run5", "--to", "c-run9"), (1, []), self.log)
        rc, up = self.make("--from", "b-run8", "--to", "c-run9")
        self.assertEqual((rc, len(up)), (0, 1), self.log)
        name = up[0].split()[1]
        rel = next(r for r in self.hub.releases if r["tag_name"] == "c-run9")
        rel["assets"].append(dict(rel["assets"][0], name=name))
        rc, up = self.make("--from", "b-run8", "--to", "c-run9")
        self.assertEqual((rc, len(up)), (0, 1), self.log)
        self.assertIn("already on the release", self.log)
        rel["assets"][0]["created_at"] = "2026-01-02T00:00:00Z"      # the APK was replaced after the patch
        rel["assets"][1]["created_at"] = "2026-01-01T00:00:00Z"
        rc, up = self.make("--from", "b-run8", "--to", "c-run9")
        self.assertEqual((rc, len(up)), (0, 2), self.log)


if __name__ == "__main__":
    unittest.main()
