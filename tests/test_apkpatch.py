"""Local tests for patchgen/ and apkpatch.py: synthetic APK pairs, no device or network.

Run from the repo root:  python3 -m unittest discover -s tests -v
Needs the zstd CLI (skipped otherwise). Patch and applier share this Python's zlib, so the stock-zlib
check is relaxed with APKPATCH_ALLOW_ANY_ZLIB=1.
"""
import hashlib, importlib.util, os, random, shutil, sys, tempfile, unittest, zipfile
from unittest import mock

sys.dont_write_bytecode = True
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "patchgen"))
os.environ["APKPATCH_ALLOW_ANY_ZLIB"] = "1"
import apkrecipe, mkpatch  # noqa: E402
import apkpatch  # noqa: E402

ZSTD = shutil.which("zstd")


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
            with mock.patch.object(apkpatch, "confirm", return_value=True), \
                    mock.patch.object(apkpatch, "log"), mock.patch.object(apkpatch.ad, "log"):
                rc = apkpatch.main([out, "--no-install", "--seed-apk", old, "--dir", os.path.join(d, "apks")])
            self.assertEqual(rc, 0)
            built = os.path.join(d, "apks", "demo", "t2", "new.apk")
            self.assertEqual(sha(built), sha(new))


if __name__ == "__main__":
    unittest.main()
