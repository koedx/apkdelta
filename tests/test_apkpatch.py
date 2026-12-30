"""Local tests for patchgen/ and apkpatch.py: synthetic APK pairs, no device or network.

Run from the repo root:  python3 -m unittest discover -s tests -v
Needs the zstd CLI (skipped otherwise). Patch and applier share this Python's zlib, so the stock-zlib
check is relaxed with APKPATCH_ALLOW_ANY_ZLIB=1.
"""
import hashlib, importlib.util, os, random, shutil, subprocess, sys, tempfile, unittest, zipfile
from unittest import mock

sys.dont_write_bytecode = True
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "patchgen"))
os.environ["APKPATCH_ALLOW_ANY_ZLIB"] = "1"
import apkrecipe, mkpatch, fenix_nightly  # noqa: E402
import apkpatch  # noqa: E402
import apd  # noqa: E402
import contextlib, io  # noqa: E402,E401


def apply(path, *argv):
    """apd install FILE ...; returns (exit code, log). Every prompt is answered yes."""
    err = io.StringIO()
    with mock.patch.object(apd, "confirm", return_value=True), mock.patch.object(apkpatch.ad, "confirm", return_value=True), \
            contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        rc = apd.main(["install", path, *argv])
    return rc, err.getvalue()

ZSTD = shutil.which("zstd")
AGE = shutil.which("age") and shutil.which("age-keygen")


def blob(seed, n):
    r = random.Random(seed)
    words = [bytes(r.choice(b"abcdefghij") for _ in range(r.randint(3, 9))) for _ in range(200)]
    out = bytearray()
    while len(out) < n:
        out += r.choice(words) + b" "
    return bytes(out[:n])


def make_apk(path, version):
    big = bytearray(blob(1, 1_500_000))
    big[700_000:700_010] = f"v{version:09d}".encode()         # a small change inside a big entry
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("AndroidManifest.xml", blob(2, 3000) + bytes([version]), zipfile.ZIP_DEFLATED, 9)
        z.writestr("classes.dex", bytes(big), zipfile.ZIP_DEFLATED, 6)
        z.writestr("assets/same.txt", blob(3, 20_000), zipfile.ZIP_DEFLATED, 6)
        z.writestr("assets/changed.txt", blob(4, 30_000) + bytes([version]), zipfile.ZIP_DEFLATED, 9)
        z.writestr("resources.arsc", blob(5, 50_000), zipfile.ZIP_STORED)
        z.writestr(f"assets/only-v{version}.txt", blob(6 + version, 5000), zipfile.ZIP_DEFLATED, 6)


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class RecipeTest(unittest.TestCase):
    def test_rebuild_is_byte_exact(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.apk")
            make_apk(p, 1)
            with open(p, "rb") as f:
                buf = f.read()
            segs, meta, lits, raws = apkrecipe.recipe(buf, log=lambda *a: None)
            self.assertEqual(lits, {})
            self.assertEqual(apkrecipe.rebuild(segs, meta, lits, raws.__getitem__), buf)


@unittest.skipUnless(ZSTD, "zstd CLI not installed")
class PatchTest(unittest.TestCase):
    def test_patch_roundtrip_from_local_seed(self):
        with tempfile.TemporaryDirectory() as d:
            old, new, out = (os.path.join(d, n) for n in ("old.apk", "new.apk", "p.apkpatch"))
            make_apk(old, 1)
            make_apk(new, 2)
            with mock.patch("builtins.print"):
                man = mkpatch.make(old, new, out, "demo", "https://example.invalid/new.apk", "t2", 1, 2,
                                   "0" * 64, "com.example.app", level="-3")
            kinds = {e["name"]: e.get("src") for e in man["plan"] if e["k"] == "entry"}
            self.assertEqual(kinds["classes.dex"], "big")
            self.assertEqual(kinds["assets/same.txt"], "same")
            self.assertEqual(kinds["assets/changed.txt"], "small")
            self.assertEqual(kinds["assets/only-v2.txt"], "new")
            self.assertLess(os.path.getsize(out), os.path.getsize(new) // 3)
            rc, log = apply(out, "--no-install", "--seed-apk", old, "--dir", os.path.join(d, "apks"),
                            "--apps", d)
            self.assertEqual(rc, 0, log)
            built = os.path.join(d, "apks", "demo", "t2", "new.apk")
            self.assertEqual(sha(built), sha(new))


@unittest.skipUnless(ZSTD and AGE, "zstd and age CLIs needed")
class EncryptedTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.key = os.path.join(self.d, "age-key.txt")
        r = subprocess.run(["age-keygen", "-o", self.key], capture_output=True, text=True, check=True)
        self.recipient = r.stderr.split("Public key: ")[1].strip()
        self.old, self.new, out = (os.path.join(self.d, n) for n in ("old.apk", "new.apk", "p.apkpatch"))
        make_apk(self.old, 1)
        make_apk(self.new, 2)
        with mock.patch("builtins.print"):
            mkpatch.make(self.old, self.new, out, "demo", "https://example.invalid/new.apk", "t2", 1, 2,
                         "0" * 64, "com.example.app", level="-3")
        self.enc = mkpatch.encrypt(out, self.recipient)

    def apply(self, *extra):
        rc, self.log = apply(self.enc, "--no-install", "--seed-apk", self.old,
                             "--dir", os.path.join(self.d, "apks"), "--apps", self.d, *extra)
        return rc

    def test_encrypted_roundtrip(self):
        self.assertTrue(self.enc.endswith(".apkpatch.age"))
        self.assertFalse(os.path.exists(self.enc[:-4]))           # plain patch removed after encryption
        with open(self.enc, "rb") as f:
            self.assertTrue(f.read(64).startswith(b"age-encryption.org/v1"))
        self.assertEqual(self.apply("--identity", self.key), 0, self.log)
        self.assertEqual(sha(os.path.join(self.d, "apks", "demo", "t2", "new.apk")), sha(self.new))
        self.assertTrue(os.path.exists(self.enc))                  # kept for reruns

    def test_post_quantum_key(self):
        key = os.path.join(self.d, "pq.txt")
        r = subprocess.run(["age-keygen", "-pq", "-o", key], capture_output=True, text=True)
        if r.returncode:
            self.skipTest("this age has no post-quantum keys (needs 1.3)")
        pub = r.stderr.split("ublic key: ")[1].split()[0]
        os.rename(self.enc, self.enc + ".x25519")
        plain = os.path.join(self.d, "p.apkpatch")
        with mock.patch("builtins.print"):
            mkpatch.make(self.old, self.new, plain, "demo", "https://example.invalid/new.apk", "t2", 1, 2,
                         "0" * 64, "com.example.app", level="-3")
        self.enc = mkpatch.encrypt(plain, pub)
        self.assertEqual(self.apply("--identity", key), 0, self.log)

    def test_wrong_identity_is_a_clear_error(self):
        other = os.path.join(self.d, "other.txt")
        subprocess.run(["age-keygen", "-o", other], capture_output=True, check=True)
        self.assertEqual(self.apply("--identity", other), 2)
        self.assertIn("could not decrypt", self.log)
        self.assertFalse(os.path.exists(self.enc[:-4] + ".part"))

    def test_missing_identity(self):
        self.assertEqual(self.apply("--identity", os.path.join(self.d, "nope.txt")), 2)
        self.assertIn("age-keygen", self.log)


class WindowTest(unittest.TestCase):
    """Which builds CI patches from, and which releases it deletes."""
    f = fenix_nightly

    def test_build_time(self):          # versionCode and archive directory of real builds
        for vc, stamp in ((2016200560, "2026-12-06-21"), (2016203728, "2026-12-23-09"), (2016204784, "2026-12-28-21"),
                          (2016204880, "2026-12-29-09")):
            self.assertEqual(self.f.build_time(vc).strftime("%Y-%m-%d-%H"), stamp)

    def test_find_builds_across_months(self):
        name = "{}-fenix-164.0a1-android-armeabi-v7a/"
        pages = {"2026/12": [name.format("2026-12-31-21-40-00"), "2026-12-31-23-10-00-fenix-164.0a1-android-arm64-v8a/"],
                 "2027/01": [name.format("2027-01-01-00-10-00"), name.format("2027-01-01-09-30-00")]}
        page = lambda url: "\n".join(next(v for k, v in pages.items() if k in url))
        vc = self.f.REF_CODE + 8 * (25 * 24 + 2)        # 2026-12-31T23Z
        with mock.patch.object(self.f, "get", page):
            found = self.f.find_builds(vc)
        self.assertEqual([u.split("/")[-2][:19] for u in found], ["2027-01-01-00-10-00", "2026-12-31-21-40-00"])

    def test_sources(self):
        day, t = 24 * 8, 1_000_000
        staged = {"a": (t - 3 * day, t - day), "b": (t - 20 * day, t - day), "c": (t - 2 * day, t - day)}
        near = [t - day, t - 2 * day, t - 3 * day]
        self.assertEqual(self.f.sources(staged, None, t, 14), near)
        self.assertEqual(self.f.sources(staged, t - 90 * day, t, 14), [t - 90 * day, *near])     # any age
        self.assertEqual(self.f.sources(staged, t - 2 * day, t, 14), [t - 2 * day, t - day, t - 3 * day])
        self.assertEqual(self.f.sources(staged, t, t, 14), near)            # the newest build is installed
        self.assertEqual(self.f.sources({}, None, t, 14), [])

    def test_outdated(self):
        staged = {"x-1-to-5": (1, 5), "x-3-to-5": (3, 5), "x-5-to-9": (5, 9)}
        self.assertEqual(self.f.outdated(staged, 9, []), ["x-1-to-5", "x-3-to-5"])
        self.assertEqual(self.f.outdated(staged, 9, [3]), ["x-1-to-5"])
        self.assertEqual(self.f.outdated(staged, 9, [5]), ["x-3-to-5"])     # one tag is enough
        self.assertEqual(self.f.outdated(staged, 9, [7]), ["x-1-to-5", "x-3-to-5"])


class PublishTest(unittest.TestCase):
    def test_no_recipient_refuses(self):
        with tempfile.NamedTemporaryFile() as f, self.assertRaises(SystemExit):
            mkpatch.encrypt(f.name, "")

    def test_recipients(self):
        ok = mkpatch.RECIPIENT.fullmatch
        self.assertTrue(ok("age1" + "q" * 58) and ok("age1pq1" + "q" * 1952))
        for bad in ("age1" + "q" * 57, "age1pq1" + "q" * 100, "AGE-SECRET-KEY-1QQ", "ssh-ed25519 AAAA"):
            self.assertFalse(ok(bad), bad)

    def test_notes_are_neutral(self):
        notes = fenix_nightly.release_notes(136_800_000, 62_000_000)
        self.assertIn("target-size: 136800000", notes)
        for word in ("fenix", "Firefox", "mozilla", "http", "sha256"):
            self.assertNotIn(word.lower(), notes.lower())


if __name__ == "__main__":
    unittest.main()
