"""CI driver: keep direct patches staged from recent armeabi-v7a Firefox Nightly builds to the newest one on
archive.mozilla.org, published as releases of koedx/apkdelta.

usage: python3 -I fenix_nightly.py [--anchor JSON] --repo OWNER/NAME --work DIR --recipient age1...
                                   [--days 14] [--jobs N] [--level "--ultra -22"]
Every patch goes straight to the newest build: a chain of daily patches costs several times as much
(docs/status.md, "Patch size against age of the base"). Patched from:
- the build in ANCHOR, whatever its age: the one apd reported as installed, {"versionCode": N} and, when known,
  "sha256" and "url". Optional: a missing or outdated report only means that build gets no patch of its own.
- every build that an existing release patches from or to, up to --days old. The release tags are the only
  record of earlier targets, so an old release goes only after the patches from its builds are published.
A build is found in the archive by its versionCode, which counts build hours (8 per hour).
Needs gh (GH_TOKEN with contents: write), curl, zstd and age. Patches are published as <tag>.apkpatch.age,
encrypted to --recipient (default $PATCH_AGE_RECIPIENT); there is no unencrypted mode. Release notes carry
only sizes (target-size: N). Tags: fenix-nightly-<source versionCode>-to-<target versionCode>.
Exit 1 when a patch failed; the others are published, and the failed build is tried again in the next run.
"""
import argparse, concurrent.futures, datetime, hashlib, json, os, re, shutil, struct, subprocess, sys, urllib.request, zipfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import mkpatch
import apkdelta as ad

APP, PACKAGE, ABI = "fenix-nightly", "org.mozilla.fenix", "armeabi-v7a"
BASE = "https://archive.mozilla.org/pub/fenix/nightly"
PREFIX = f"{APP}-"
UTC = datetime.timezone.utc
# versionCode 2016200560 was built in the hour from 2026-12-06T21Z; each later hour adds 8.
REF_CODE, REF_TIME = 2016200560, datetime.datetime(2026, 12, 6, 21, tzinfo=UTC)
NEAR = datetime.timedelta(hours=3)      # directory names were within an hour of it; builds are 12 h apart


def say(*a):
    print(*a, flush=True)


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "apkdelta-patchgen"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode()


def month_builds(when):
    """[(build time, stamp, APK URL)] of the archive's folder for the month of `when`, oldest first."""
    m = when.strftime("%Y/%m")
    found = set(re.findall(rf"(\d{{4}}-\d\d-\d\d-\d\d-\d\d-\d\d)-fenix-([0-9.]+a1)-android-{ABI}/", get(f"{BASE}/{m}/")))
    return [(datetime.datetime.strptime(stamp, "%Y-%m-%d-%H-%M-%S").replace(tzinfo=UTC), stamp,
             f"{BASE}/{m}/{stamp}-fenix-{ver}-android-{ABI}/fenix-{ver}.multi.android-{ABI}.apk")
            for stamp, ver in sorted(found)]


def newest_build():
    now = datetime.datetime.now(UTC)
    for when in (now, now.replace(day=1) - datetime.timedelta(days=1)):
        builds = month_builds(when)
        if builds:
            return builds[-1][1:]
    raise SystemExit("no Nightly builds found in the last two months")


def build_time(vc):
    return REF_TIME + datetime.timedelta(hours=(vc - REF_CODE) // 8)


def find_builds(vc):
    """Archive URLs of the builds made around the time versionCode vc stands for, nearest first."""
    t = build_time(vc)
    months = {(d.year, d.month): d for d in (t - NEAR, t + NEAR)}
    near = [(abs(when - t), url) for d in months.values() for when, _, url in month_builds(d) if abs(when - t) <= NEAR]
    return [url for _, url in sorted(near)]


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
    """{tag: (source versionCode, target versionCode)} of the staged patches."""
    out = gh("release", "list", "--repo", repo, "--limit", "200", "--json", "tagName").stdout
    tags = (re.fullmatch(rf"{PREFIX}(\d+)-to-(\d+)", r["tagName"]) for r in json.loads(out))
    return {m.group(0): (int(m.group(1)), int(m.group(2))) for m in tags if m}


def sources(staged, reported, target, days):
    """versionCodes to patch from: the reported build first, then the known ones up to `days` old, newest first."""
    oldest = target - days * 24 * 8
    known = {vc for pair in staged.values() for vc in pair if oldest <= vc < target} - {reported}
    first = [reported] if reported and reported < target else []
    return first + sorted(known, reverse=True)


def outdated(staged, target, failed):
    """Tags of patches to an older target, without one for each failed build: the tag is its only record, so the
    next run tries it again."""
    old = {tag: pair for tag, pair in staged.items() if pair[1] < target}
    keep = {next((tag for tag, pair in sorted(old.items()) if vc in pair), None) for vc in failed}
    return [tag for tag in old if tag not in keep]


def release_notes(target_size, patch_size):
    """Neutral notes: the target's name, URL and digest stay inside the encrypted manifest. apd reads
    target-size for its worth-it verdict."""
    return (f"Encrypted patch, {patch_size:,} B vs full APK {target_size:,} B "
            f"(saves {100 * (1 - patch_size / target_size):.0f}%). Apply with apd upgrade (koedx/apkdelta).\n\n"
            f"target-size: {target_size}")


def fetch_source(vc, reported, dest):
    """Download the archive build with versionCode vc to dest, checked against the report when it is that one."""
    known = reported if reported.get("versionCode") == vc else {}
    for url in ([known["url"]] if known.get("url") else find_builds(vc)):
        fetch(url, dest)
        if version_code(dest) == vc and known.get("sha256") in (None, sha_file(dest)):
            return
    raise ValueError(f"the archive has no build with versionCode {vc}" + (" and the reported SHA-256" if known else ""))


def stage(a, vc, reported, target, url, stamp, tvc, signer):
    """Make, encrypt and publish the patch from build vc. Runs in its own process."""
    tag = f"{PREFIX}{vc}-to-{tvc}"
    work = os.path.join(a.work, str(vc))
    os.makedirs(work, exist_ok=True)
    try:
        seed = os.path.join(work, "seed.apk")
        fetch_source(vc, reported, seed)
        if cert(seed) != signer:
            raise ValueError("signed with another certificate, so Android would refuse the update")
        out = os.path.join(work, f"{tag}.apkpatch")
        man = mkpatch.make(seed, target, out, APP, url, stamp, vc, tvc, signer, PACKAGE, a.level)
        out, full = mkpatch.encrypt(out, a.recipient), man["target"]["size"]
        size = os.path.getsize(out)
        if full - size < ad.MIN_SAVED:
            return f"{tag}: not published, it saves too little ({size:,} of {full:,} B)"
        gh("release", "create", tag, out, "--repo", a.repo, "--title", tag, "--notes", release_notes(full, size),
           "--latest=false")
        return f"{tag}: published, {size:,} of {full:,} B"
    except subprocess.CalledProcessError as e:
        raise ValueError(f"{e.cmd[0]} failed ({e.returncode}): {(e.stderr or '')[-300:]}")
    except SystemExit as e:                 # mkpatch's way to refuse; it must not end the pool
        raise ValueError(str(e))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--anchor", default=""); ap.add_argument("--repo", required=True)
    ap.add_argument("--work", required=True); ap.add_argument("--level", default="--ultra -22")
    ap.add_argument("--days", type=int, default=14, help="patch from known builds up to this old")
    ap.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1), help="patches made at once (2 GB of RAM each)")
    ap.add_argument("--recipient", default=os.environ.get("PATCH_AGE_RECIPIENT", ""),
                    help="age public key (age1...) the patch is encrypted to; required")
    a = ap.parse_args(argv)
    a.recipient = a.recipient.strip()
    if not mkpatch.RECIPIENT.fullmatch(a.recipient):
        raise SystemExit("no valid age recipient (repo variable PATCH_AGE_RECIPIENT): refusing to publish "
                         "an unencrypted patch")
    reported = json.loads(a.anchor) if a.anchor.strip() else {}
    staged = releases(a.repo)
    if not staged and not reported:
        say("no build known to patch from; report the installed one with: apd anchor " + APP)
        return 0
    stamp, url = newest_build()
    say(f"newest: {url}")
    os.makedirs(a.work, exist_ok=True)
    target = os.path.join(a.work, "target.apk")
    fetch(url, target)
    tvc, signer = version_code(target), cert(target)
    wanted = sources(staged, reported.get("versionCode"), tvc, a.days)
    todo = [vc for vc in wanted if f"{PREFIX}{vc}-to-{tvc}" not in staged]
    say(f"target versionCode {tvc}; patches from {len(wanted)} build(s), {len(wanted) - len(todo)} already there; "
        f"to make: {', '.join(map(str, todo)) or 'none'}")
    failed = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=max(1, a.jobs)) as pool:
        jobs = {pool.submit(stage, a, vc, reported, target, url, stamp, tvc, signer): vc for vc in todo}
        for job in concurrent.futures.as_completed(jobs):
            try:
                say(job.result())
            except Exception as e:
                failed.append(jobs[job])
                say(f"error: patch from {jobs[job]}: {e}")
    for tag in outdated(staged, tvc, failed):
        say(f"delete release {tag}")
        gh("release", "delete", tag, "--repo", a.repo, "--yes", "--cleanup-tag")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
