"""CI driver: keep one patch staged from the anchor (the build installed on the tablet) to the newest
armeabi-v7a Firefox Nightly on archive.mozilla.org, published as a release of the patches repo.

usage: python3 -I fenix_nightly.py --anchor JSON --repo OWNER/NAME --work DIR --recipient age1... [--level "--ultra -22"]
ANCHOR is {"versionCode": N, "sha256": hex, "size": N, "url": archive APK URL}, set by apd (apkpatch engine) after an
asserted install. Needs gh (GH_TOKEN with contents: write), curl, zstd and age.
The patch is published as <tag>.apkpatch.age, encrypted to --recipient (default $PATCH_AGE_RECIPIENT);
there is no unencrypted mode. Release notes carry only sizes (target-size: N).
Releases are tagged fenix-nightly-<anchor versionCode>-to-<target versionCode>; every other
fenix-nightly-* release is deleted once the current one exists.
"""
import argparse, datetime, hashlib, json, os, re, struct, subprocess, sys, urllib.request, zipfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import mkpatch
import apkdelta as ad

APP, PACKAGE, ABI = "fenix-nightly", "org.mozilla.fenix", "armeabi-v7a"
BASE = "https://archive.mozilla.org/pub/fenix/nightly"
PREFIX = f"{APP}-"


def say(*a):
    print(*a, flush=True)


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "apkdelta-patchgen"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode()


def newest_build():
    now = datetime.datetime.now(datetime.timezone.utc)
    prev = (now.replace(day=1) - datetime.timedelta(days=1))
    for m in (now.strftime("%Y/%m"), prev.strftime("%Y/%m")):
        dirs = sorted(set(re.findall(rf"(\d{{4}}-\d\d-\d\d-\d\d-\d\d-\d\d)-fenix-([0-9.]+a1)-android-{ABI}/",
                                     get(f"{BASE}/{m}/"))))
        if dirs:
            stamp, ver = dirs[-1]
            return stamp, f"{BASE}/{m}/{stamp}-fenix-{ver}-android-{ABI}/fenix-{ver}.multi.android-{ABI}.apk"
    raise SystemExit("no Nightly builds found in the last two months")


def version_code(apk):
    """versionCode from the binary AndroidManifest.xml (attribute resource id 0x0101021b)."""
    d = zipfile.ZipFile(apk).read("AndroidManifest.xml")
    p, resmap = 8, []
    while p < len(d):
        typ, hsize, size = struct.unpack_from("<HHI", d, p)
        if typ == 0x0180:
            resmap = list(struct.unpack_from(f"<{(size - 8) // 4}I", d, p + 8))
        elif typ == 0x0102:
            attr_start, attr_size, count = struct.unpack_from("<HHH", d, p + 16 + 8)
            a = p + 16 + attr_start
            for k in range(count):
                _, name, _, _, _, dtype, data = struct.unpack_from("<IIIHBBI", d, a + k * attr_size)
                if name < len(resmap) and resmap[name] == 0x0101021B:
                    return data
            break
        p += size
    raise SystemExit(f"no versionCode in {apk}")


def cert(apk):
    s = ad.LocalFile(apk)
    ents, cd, re_ = ad.parse_zip(s, s.size)
    certs = ad.signer_certs(s, ents, cd, re_)
    if len(certs) != 1:
        raise SystemExit(f"expected one signer in {apk}, got {certs}")
    return next(iter(certs))


def sha_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def fetch(url, dest):
    say(f"download {url}")
    subprocess.run(["curl", "-fL", "--retry", "5", "--retry-all-errors", "--no-progress-meter", "-o", dest, url],
                   check=True)


def gh(*args, check=True):
    return subprocess.run(["gh", *args], check=check, capture_output=True, text=True)


def releases(repo):
    out = gh("release", "list", "--repo", repo, "--limit", "100", "--json", "tagName").stdout
    return [r["tagName"] for r in json.loads(out) if r["tagName"].startswith(PREFIX)]


def prune(repo, keep):
    for tag in releases(repo):
        if tag != keep:
            say(f"delete release {tag}")
            gh("release", "delete", tag, "--repo", repo, "--yes", "--cleanup-tag")


def release_notes(target_size, patch_size):
    """Neutral notes: the target's name, URL and digest stay inside the encrypted manifest. apd reads
    target-size for its worth-it verdict."""
    return (f"Encrypted patch, {patch_size:,} B vs full APK {target_size:,} B "
            f"(saves {100 * (1 - patch_size / target_size):.0f}%). Apply with apd upgrade (koedx/apkdelta).\n\n"
            f"target-size: {target_size}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--anchor", required=True); ap.add_argument("--repo", required=True)
    ap.add_argument("--work", required=True); ap.add_argument("--level", default="--ultra -22")
    ap.add_argument("--recipient", default=os.environ.get("PATCH_AGE_RECIPIENT", ""),
                    help="age public key (age1...) the patch is encrypted to; required")
    a = ap.parse_args()
    a.recipient = a.recipient.strip()
    if not re.fullmatch(r"age1[0-9a-z]{58}", a.recipient):
        raise SystemExit("no valid age recipient (repo variable PATCH_AGE_RECIPIENT): refusing to publish "
                         "an unencrypted patch")
    if not a.anchor.strip():
        say("no anchor set (variable FENIX_NIGHTLY_ANCHOR); nothing to do")
        return
    anc = json.loads(a.anchor)
    stamp, url = newest_build()
    say(f"anchor: versionCode {anc['versionCode']} {anc['url']}")
    say(f"newest: {url}")
    if url == anc["url"]:
        say("the anchor is the newest build; no patch needed")
        prune(a.repo, None)
        return
    os.makedirs(a.work, exist_ok=True)
    seed, target = os.path.join(a.work, "seed.apk"), os.path.join(a.work, "target.apk")
    fetch(url, target)
    tvc = version_code(target)
    tag = f"{PREFIX}{anc['versionCode']}-to-{tvc}"
    if tag in releases(a.repo):
        say(f"{tag} already published")
        prune(a.repo, tag)
        return
    fetch(anc["url"], seed)
    if sha_file(seed) != anc["sha256"] or version_code(seed) != anc["versionCode"]:
        raise SystemExit("the anchor URL does not hold the anchored build (SHA-256 or versionCode differs)")
    out = os.path.join(a.work, f"{tag}.apkpatch")
    man = mkpatch.make(seed, target, out, APP, url, stamp, anc["versionCode"], tvc, cert(target), PACKAGE, a.level)
    out = mkpatch.encrypt(out, a.recipient)
    notes = release_notes(man["target"]["size"], os.path.getsize(out))
    gh("release", "create", tag, out, "--repo", a.repo, "--title", tag, "--notes", notes, "--latest=false")
    say(f"published {tag}")
    prune(a.repo, tag)


if __name__ == "__main__":
    main()
