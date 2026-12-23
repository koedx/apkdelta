"""CI: add update patches from older releases of an app to a newer one, as assets of the newer release.

usage: python3 -I release_patches.py --repo OWNER/NAME --asset GLOB [--from "TAG ..."] [--to TAG] [--count N] --work DIR
Needs gh (GH_TOKEN), bsdiff (apt). Run by .github/workflows/release-patches.yml. Format: ../bspatch.py.
Each patch is applied with apd's own applier and compared with the release digest before it is uploaded.
Skipped, with the reason: a release without a digest, the same APK, one signed with another certificate
(Android refuses that update), a patch that already exists (unless the APK was uploaded again after it, as a
re-run of a build does: then it is made anew), and one above 90% of the full APK. A tag
given with --from that cannot be patched is an error; an automatically chosen one is only reported.
"""
import argparse, os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import apkdelta as ad
import bspatch

API = os.environ.get("APKDELTA_API") or "https://api.github.com"


def say(msg):
    print(msg, flush=True)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(f"- {msg}\n")


def certs(path):
    src = ad.LocalFile(path)
    return set(ad.signer_certs(src, *ad.parse_zip(src, src.size)))


def download(repo, rel, work):
    """The release's APK, checked against its digest."""
    d = os.path.join(work, rel["sha"][:16])
    path = os.path.join(d, rel["name"])
    if not os.path.exists(path):
        os.makedirs(d, exist_ok=True)
        subprocess.run(["gh", "release", "download", rel["tag"], "--repo", repo, "--pattern", rel["name"],
                        "--dir", d], check=True)
    if not ad.verify(path, rel["size"], rel["sha"]):
        raise SystemExit(f"{rel['tag']}: the downloaded APK does not match its release digest")
    return path


def choose(api, cfg, token, to, frm, count):
    """(target release, [source releases]) in apd's own release order."""
    ranked = []
    for tag, asset in ad.ranked_releases(api, cfg, token):
        try:
            ranked.append(ad.describe(tag, asset))
        except ad.Fail as e:
            say(f"{tag}: skipped, {e}")
    by_tag = {r["tag"]: r for r in ranked}
    find = lambda t: by_tag.get(t) or ad.release_by_tag(api, cfg, t, token)
    if not to and not ranked:
        raise SystemExit("no release with a matching asset and digest")
    target = find(to) if to else ranked[0]
    if frm:
        return target, [find(t) for t in frm]
    tags = [r["tag"] for r in ranked]
    older = ranked[tags.index(target["tag"]) + 1:] if target["tag"] in tags else []
    return target, older[:count]


def make(old, new, src, dst, out, work):
    """bsdiff old -> new, rewritten as a format 2 patch, then applied and checked."""
    raw, check = os.path.join(work, "raw.bsdiff"), os.path.join(work, "check.apk")
    t = time.monotonic()
    subprocess.run(["bsdiff", old, new, raw], check=True)
    with open(raw, "rb") as f:
        ctrl, diff, extra, _ = bspatch.read_bsdiff40(f.read())
    os.remove(raw)
    side = lambda r: {k: r[k] for k in ("sha", "size", "tag", "name")}
    rename = lambda d: {"sha256": d.pop("sha"), **d}
    bspatch.write(out, ctrl, diff, extra, rename(side(src)), rename(side(dst)))
    try:
        bspatch.apply(out, old, check)      # raises unless the result has the release's SHA-256
    finally:
        if os.path.exists(check):
            os.remove(check)
    return time.monotonic() - t


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--repo", required=True)
    p.add_argument("--asset", required=True, help="APK asset name or glob")
    p.add_argument("--from", dest="frm", default="", help="tags to patch from, space-separated")
    p.add_argument("--to", default="", help="tag to patch to (default: the newest)")
    p.add_argument("--count", type=int, default=3, help="without --from: how many older releases")
    p.add_argument("--work", required=True)
    a = p.parse_args(argv)
    cfg = dict(repo=a.repo, asset=a.asset, latest="run-number", private=False)
    token = os.environ.get("GH_TOKEN")
    asked = a.frm.split()
    target, sources = choose(API, cfg, token, a.to.strip(), asked, a.count)
    say(f"target {target['tag']} ({target['name']}, {ad.mb(target['size'])}); "
        f"from: {', '.join(r['tag'] for r in sources) or 'nothing older'}")
    os.makedirs(a.work, exist_ok=True)
    have = {q["name"] for q in target["patches"] if q["uploaded"] >= target["uploaded"]}
    refused, new = 0, None
    for src in sources:
        name = bspatch.patch_name(target["name"], src["sha"])
        if name in have:
            say(f"{src['tag']}: {name} is already on the release")
            continue
        why = None
        if src["sha"] == target["sha"]:
            why = "the same APK"
        else:
            new = new or download(a.repo, target, a.work)
            old = download(a.repo, src, a.work)
            if not certs(new) or certs(old) != certs(new):
                why = "signed with another certificate, so Android would refuse the update"
        if not why:
            out = os.path.join(a.work, name)
            took = make(old, new, src, target, out, a.work)
            size = os.path.getsize(out)
            if size * 100 > target["size"] * ad.MAX_DELTA_PCT:
                why = f"the patch ({ad.mb(size)}) saves too little"
        if why:
            say(f"{src['tag']}: skipped, {why}")
            refused += bool(asked)
            continue
        subprocess.run(["gh", "release", "upload", target["tag"], out, "--repo", a.repo, "--clobber"], check=True)
        have.add(name)
        say(f"{src['tag']}: {name}, {ad.mb(size)} instead of {ad.mb(target['size'])} "
            f"(made and checked in {took:.0f} s)")
    return 1 if refused else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ad.Fail, bspatch.PatchError) as e:
        sys.exit(f"error: {e}")
