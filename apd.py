#!/usr/bin/env python3
"""apd - check, update and install APKs over a constrained connection (koedx/apkdelta).

Verbs:
  check   [app ...]       installed vs latest and what an update would download; no prompts; exit 100 if updates
  update  [app ...]       update every app that has an update (default: all configured): one [y/N] for the batch
  install <app> [tag]     a given release, a first install, or the latest; one [y/N]
  anchor  <app> <url>     patches apps: assert the installed build and make it the anchor CI patches from
  apply   <file>          rebuild and install from a local .apkpatch(.age) file

Each app (apps/<app>.toml) is updated one way: range deltas against GitHub release assets (apkdelta.py),
or binary patches staged by CI (apkpatch.py). Logs go to stderr. stdout: the path of each verified APK
(check: the names of apps with an update). Exit codes: 0 ok (also a declined prompt), 1 install failed,
2 preflight or usage, 3 network, 4 verification, 100 check found an update, 130 interrupted. A batch
reports the first failure's code. Design: docs/design.md.
"""
import argparse, os, sys, types

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import apkdelta as ad     # noqa: E402
import apkpatch as ap     # noqa: E402
from apkdelta import Fail, SeedFail, banner, clean, colored, confirm, log, mb, warn  # noqa: E402

APP_VERSION, REVISION_DATE = ad.APP_VERSION, ad.REVISION_DATE

UPDATES = ("update", "differs")         # statuses that count as an update
STATUS_TEXT = {
    "current": "up to date",
    "update": "update available",
    "differs": "update available (installed build is not one of the recent releases)",
    "absent": "not installed",
    "unknown": "unknown",
    "error": "check failed",
}


class Job:
    """One app's pending work. run() does it after the prompt and returns the verified APK path;
    cleanup lists the files to offer deleting afterwards."""

    def __init__(self, app, label, run, question):
        self.app, self.label, self._run, self.question, self.cleanup = app, label, run, question, []

    def run(self):
        return self._run(self)


def new_row(name):
    return dict(app=name, status="unknown", installed="", latest="", transfer="", note="")


def show_installed(inst):
    log(f"  installed : {inst['name'] or '?'} (versionCode {inst['code'] if inst['code'] is not None else '?'}), "
        f"base.apk {mb(inst['size'])}")


# ---------------------------------------------------------------- release apps (range deltas)

def release_app(a, name, cfg, adb, rates, ctxs, mode, tag=None):
    """Status of a release app and, for update/install, its planned Job. mode: check, update, install."""
    row = new_row(name)
    pkg = cfg["package"]
    appdir = os.path.join(os.path.abspath(a.dir), name)
    log(f"  {cfg['repo']}  asset {cfg['asset']}  package {pkg}")
    log(f"  cache {appdir}")
    tok = []

    def token():
        """Looked up once, and only when the network is used."""
        if cfg["private"] and not tok:
            tok.append(ad.github_token())
        return tok[0] if tok else None

    inst, known = None, adb is not None
    if adb:
        try:
            inst = ad.installed_info(adb, pkg)
        except SeedFail as e:
            warn(f"installed state unknown: {e}")
            known = False
        if inst:
            show_installed(inst)
            row["installed"] = f"{inst['name'] or '?'}"
        elif known:
            log(f"  installed : no ({pkg} is not installed)")
            row["status"], row["installed"] = "absent", "-"

    # ---- release: a given tag from the cache first; the latest needs the network
    cached = rel = good = None
    if tag:
        cached = ad.cached_apk(appdir, tag, cfg["asset"])
        if cached:
            log(f"  cached and verified: {cached['path']}; no network needed")
        else:
            log(f"  no verified cache for {clean(tag)}; asking GitHub")
            rel = ad.release_by_tag(a.api, cfg, tag, token())
    else:
        try:
            ranked = ad.ranked_releases(a.api, cfg, token())
        except Fail:
            tags = ad.cached_tags(appdir)
            if tags:
                log(f"  cached tags installable offline (apd install {name} TAG): {clean(', '.join(tags))}")
            raise
        good = []
        for t, asset in ranked:
            if ad.DIGEST.fullmatch(asset.get("digest") or ""):
                good.append(ad.describe(t, asset, cfg["private"]))
            elif not good:
                warn(f"skipping {clean(t)}: its asset has no SHA-256 digest")
        if not good:
            raise Fail(f"no release with a SHA-256-verifiable asset matching {cfg['asset']!r}", 3)
        rel = good[0]
        log(f"  latest by rule '{cfg['latest']}': {clean(rel['tag'])} ({len(good)} release(s) usable)")
        cached = ad.cached_apk(appdir, rel["tag"], cfg["asset"])
        if cached and cached["sha"] != rel["sha"]:
            warn("cached APK differs from the published asset (re-uploaded?); downloading again")
            cached = None
        elif cached:
            log(f"  already cached and verified: {cached['path']}")
    info = cached or rel
    row["latest"] = clean(info["tag"])
    log(f"  {clean(info['tag'])}: {clean(info['name'])}, {info['size']} bytes ({mb(info['size'])}), sha256 {info['sha']}")

    # ---- status: which release is installed (size first; hash only on a size match)
    if inst:
        cands = good or [info]
        same = [r for r in cands if r["size"] == inst["size"]]
        hit = next((r for r in same if r["sha"] == ad.installed_sha(adb, inst)), None) if same else None
        if hit and hit["sha"] == info["sha"]:
            row["status"], row["installed"] = "current", clean(info["tag"])
        elif hit:
            row["status"], row["installed"] = "update", clean(hit["tag"])
            behind = good.index(hit) if good else 0
            log(f"  installed = release {clean(hit['tag'])} ({behind} release{'s' if behind != 1 else ''} behind)")
        else:
            row["status"] = "differs"
            log(f"  installed base.apk matches none of the {len(cands)} recent release(s) by size and SHA-256")
    log(f"  status    : {STATUS_TEXT[row['status']]}")

    if row["status"] == "current" and not tag:
        if mode == "install":
            log(f"  nothing to do (apd install {name} {clean(info['tag'])} reinstalls it)")
        return row, None
    if mode == "update" and row["status"] not in UPDATES:
        row["note"] = {"absent": f"apd install {name}", "unknown": "no adb device"}.get(row["status"], "")
        return row, None

    # ---- plan
    banner(f"Transfer plan {name}")
    first = not inst
    final = cached["path"] if cached else os.path.join(ad.tag_dir(appdir, rel["tag"]), rel["name"])
    segs = remote = part = state = None
    certs, ctx = {}, {}
    if cached:
        row["transfer"] = "cached"
        log("  mode      : cached: install needs no download")
        if first and mode != "check":
            src = ad.LocalFile(final)
            try:
                certs = ad.signer_certs(src, *ad.parse_zip(src, src.size))
            except Fail as e:
                warn(f"cannot read the APK structure: {e}")
    else:
        size = rel["size"]
        remote = ctx["remote"] = ad.Remote(rel["url"], token())
        ctxs.append(ctx)
        state = ad.DeltaState(appdir)
        part = ad.Partial(final, rel)
        if part.note:
            warn(part.note)
        if mode != "check":
            probe = appdir
            while not os.path.exists(probe):
                probe = os.path.dirname(probe)
            free = ad.shutil.disk_usage(probe).free
            need = size - part.have + ad.MARGIN
            log(f"  free space {mb(free)}; need up to {mb(need)} "
                f"({'below 1 GiB' if need < ad.GIB else f'{need / ad.GIB:.1f} GiB'})")
            if free < need:
                raise Fail(f"not enough free space for {appdir}", 2)
        segs, why, new = ad.decide(a, rel, remote, adb, inst and inst["path"], part, state, rates, ctx,
                                   need_zip=first and mode != "check")
        if first and new:
            certs = ad.signer_certs(remote, *new)
        if part.have:
            log(f"  resume    : {mb(part.have)} already in {part.path}")
        left = size - part.have
        if segs:
            todo = ad.trim(segs, part.have)
            copy = sum(e - s for k, s, e, _ in todo if k == "copy")
            fetch = left - copy
            log("  mode      : delta")
            log(f"  from seed : {mb(copy)} in {sum(k == 'copy' for k, *_ in todo)} segment(s)")
            log(f"  download  : {mb(fetch)} in {sum(k == 'fetch' for k, *_ in todo)} range request(s)")
            log(f"  bandwidth : {ad.savings(fetch, size)}")
            log(f"  fallback  : full download of up to {mb(size)} if the delta fails")
            row["transfer"] = f"delta {mb(fetch)} of {mb(size)}"
        else:
            fetch = left
            log(f"  mode      : full download ({why})")
            log(f"  download  : {mb(fetch)} of {mb(size)}")
            if part.have:
                log(f"  fallback  : full download of {mb(size)} if the resumed file fails verification")
            row["transfer"] = f"full {mb(fetch)}"
        log(f"  planning used {mb(remote.bytes)} of network in {remote.requests} request(s)")
        log(f"  save to   : {final}")
    if mode == "check":
        log(f"  run       : apd {'install' if row['status'] == 'absent' else 'update'} {name}")
        return row, None
    if not a.no_install:
        log(f"  install   : adb -s {adb.serial} install -r" if adb else
            "  install   : no usable adb device right now; it is looked for again after the download")
    if first:
        ad.show_certs(certs)
        if not certs and not a.no_install:
            raise Fail("not installing: first install (or unknown state) without a readable signing certificate", 4)

    def run(job):
        if not cached:
            ad.transfer(rel, final, part, segs, ctx.get("seed"), remote, state)
            if first and certs:
                src = ad.LocalFile(final)
                if set(ad.signer_certs(src, *ad.parse_zip(src, src.size))) != set(certs):
                    raise Fail(f"signing certificate in the downloaded APK differs from the one shown; "
                               f"not installing {final}", 4)
        if a.no_install:
            log("  APK ready (not installed)")
            return final
        ad.install(a, pkg, final)
        job.cleanup = ad.prune_candidates(appdir, final)
        return final

    what = f"{name} {clean(info['tag'])}"
    if cached:
        label, question = f"{what}: install the cached APK", f"Install cached {what} ({mb(info['size'])}) over {pkg}?"
    else:
        label = f"{what}: {row['transfer']}"
        question = (f"Download {what} ({mb(fetch)} to fetch)"
                    + (", without installing?" if a.no_install else f" and install it as {pkg}?"))
    return row, Job(name, label, run, question)


# ---------------------------------------------------------------- patches apps (binary patches)

def patch_app(a, name, cfg, adb, rates, mode):
    row = new_row(name)
    pkg, repo = cfg["package"], cfg["patches"]
    log(f"  patches from {repo}  package {pkg}")
    if mode == "install":
        raise Fail(f"{name} is updated only by staged patches (apd update {name}); for a first install, "
                   f"adb install the archive APK, then apd anchor {name} URL", 2)
    if not adb:
        log("  status    : unknown (no adb device to read the installed versionCode)")
        row["note"] = "no adb device"
        return row, None
    inst = ad.installed_info(adb, pkg)
    if not inst:
        log(f"  installed : no ({pkg} is not installed)")
        log(f"  status    : {STATUS_TEXT['absent']}; adb install the archive APK, then apd anchor {name} URL")
        row["status"], row["installed"] = "absent", "-"
        return row, None
    show_installed(inst)
    vc = inst["code"]
    if vc is None:
        raise Fail(f"could not read the versionCode of {pkg}", 2)
    row["installed"] = str(vc)
    series = ad.patch_series(a.api, repo, name)
    log(f"  staged    : " + (", ".join(clean(r["tag"]) for r in series) or f"none on {repo}"))
    if series:
        row["latest"] = str(series[0]["dst"])
    staged = next((r for r in series if r["src"] == vc), None)
    if not staged:
        if any(r["dst"] == vc for r in series):
            row["status"] = "current"
            log(f"  status    : {STATUS_TEXT['current']} (the staged patch's target is installed)")
        elif series:
            row["note"] = f"staged patch starts at {series[0]['src']}"
            log(f"  status    : unknown: the staged patch starts at versionCode {series[0]['src']}, not the "
                f"installed {vc}; after a manual update, anchor it with apd anchor {name} URL")
        else:
            log("  status    : unknown: nothing staged (up to date, or the workflow has not run)")
        return row, None
    row["status"], row["latest"] = "update", str(staged["dst"])
    log(f"  status    : {STATUS_TEXT['update']}: versionCode {vc} -> {staged['dst']}")
    row["transfer"] = f"patch {mb(staged['size'])}" + (f" of {mb(staged['full'])}" if staged["full"] else "")
    log(f"  download  : patch {mb(staged['size'])} ({clean(staged['name'])}), then a rebuild on this device")
    if staged["full"]:
        log(f"  bandwidth : {ad.savings(staged['size'], staged['full'])}")
        r, src = rates.current()
        log(f"  link      : download {ad.rate(r['bw_Bps'])} ({src['bw_Bps']}), "
            f"rebuild {ad.rate(r['rebuild_Bps'])} ({src['rebuild_Bps']})")
        worth, reason = ad.patch_verdict(staged["size"], staged["full"], r)
        if worth:
            log(f"  verdict   : patch {reason}")
        else:
            warn(f"a full download looks cheaper: {reason}; there is no full-download path for a patches app, "
                 f"so declining leaves the update to a manual install")
            row["transfer"] += " (full looks cheaper)"
    if mode == "check":
        log(f"  run       : apd update {name}")
        return row, None
    if a.full:
        raise Fail(f"--full: {name} has no full-download path (patches only)", 2)

    def run(job):
        ap.keepalive(repo, name)
        path = ap.fetch_patch(staged, a.patches, rates)
        p = ap.load(path, a.identity)
        pl = ap.prepare(p, adb, [], a.dir, a.no_install, app=name)
        if pl is None:
            return None
        final = ap.execute(p, pl, adb, a.no_install, rates)
        if not a.no_install:
            ap.set_anchor(adb, pkg, repo, name, p.tg["url"], p.tg["sha256"], p.tg["versionCode"])
            job.cleanup = ap.cleanup_files(p, final)
        return final

    steps = "download the patch, rebuild" + ("" if a.no_install else f", install, move the anchor on {repo}")
    label = f"{name} {vc} -> {staged['dst']}: {row['transfer']} ({steps})"
    return row, Job(name, label, run, f"{steps.capitalize()} for {name}?")


# ---------------------------------------------------------------- batch

def find_adb(a):
    banner("Device")
    try:
        return ad.Adb(a.serial)
    except SeedFail as e:
        warn(f"installed state unknown: {e}")
        return None


def survey(a, names, adb, rates, ctxs, mode, tag=None):
    """Check each app (and plan its job for update/install). Returns rows and jobs; a failing app becomes
    an error row and the others go on."""
    rows, jobs = [], []
    for name in names:
        banner(f"{'Check' if mode == 'check' else 'Plan'} {clean(name)}")
        try:
            cfg = ad.load_config(a.apps, name)
            if cfg["kind"] == "patch":
                if tag:
                    raise Fail(f"{name} is updated only by staged patches; a tag does not apply", 2)
                row, job = patch_app(a, name, cfg, adb, rates, mode)
            else:
                row, job = release_app(a, name, cfg, adb, rates, ctxs, mode, tag)
        except Fail as e:
            log(colored(f"  error: {e}", "31"))
            row, job = dict(new_row(name), status="error", transfer=str(e), code=e.code), None
        rows.append(row)
        if job:
            jobs.append(job)
    return rows, jobs


def summary(rows):
    banner(f"Summary {ad.utcnow()}")
    w = max(len(r["app"]) for r in rows)
    for r in rows:
        ver = f"{r['installed']} -> {r['latest']}" if r["status"] in UPDATES else (r["installed"] or r["latest"])
        line = f"  {clean(r['app']):<{w}}  {r['status']:<8} {clean(ver):<34} {clean(r['transfer'] or r['note'])}"
        color = {"current": "32", "error": "31"}.get(r["status"], "33" if r["status"] in UPDATES else "0")
        log(colored(line.rstrip(), color))


def first_error(rows):
    errors = [r for r in rows if r["status"] == "error"]
    if errors:
        log(colored(f"\n  {len(errors)} app(s) failed; exit {errors[0]['code']}", "31"))
        return errors[0]["code"]
    return 0


def do_jobs(a, jobs, rows, question):
    """One prompt for the batch, then each job; a failing job does not stop the others. One more prompt
    offers the files the batch left behind (older cached APKs, built APKs and patch files)."""
    if not jobs:
        log("\n  nothing to do")
        return first_error(rows)
    banner("Batch")
    for j in jobs:
        log(f"  {j.label}")
    if a.dry_run:
        log("\n  --dry-run: stopping; nothing was written")
        return first_error(rows)
    if not confirm(question):
        log("  cancelled; nothing changed")
        return first_error(rows)
    byname = {r["app"]: r for r in rows}
    leftovers = []
    for j in jobs:
        banner(f"Update {clean(j.app)}")
        try:
            path = j.run()
            if path:
                print(path, flush=True)
            leftovers += j.cleanup
        except Fail as e:
            log(colored(f"  error: {e}", "31"))
            byname[j.app].update(status="error", code=e.code, transfer=str(e))
    if not ad.delete_files(leftovers, "Leftover files", "Delete these older cached and used files"):
        if not leftovers:
            log("\n  no older cached APKs or used patch files to clean up")
    return first_error(rows)


# ---------------------------------------------------------------- verbs

def cmd_check(a, rates, ctxs):
    names = a.names or ad.list_apps(a.apps)
    if not names:
        log(f"no configured apps in {a.apps}")
        return 2
    rows, _ = survey(a, names, find_adb(a), rates, ctxs, "check")
    summary(rows)
    for r in rows:
        if r["status"] in UPDATES:
            print(r["app"])
    return first_error(rows) or (100 if any(r["status"] in UPDATES for r in rows) else 0)


def cmd_update(a, rates, ctxs):
    names = a.names or ad.list_apps(a.apps)
    if not names:
        log(f"no configured apps in {a.apps}")
        return 2
    rows, jobs = survey(a, names, find_adb(a), rates, ctxs, "update")
    summary(rows)
    if len(jobs) == 1:
        return do_jobs(a, jobs, rows, jobs[0].question)
    return do_jobs(a, jobs, rows, f"Update {len(jobs)} apps as listed"
                   f"{' (download only, no install)' if a.no_install else ''}?")


def cmd_install(a, rates, ctxs):
    rows, jobs = survey(a, [a.app], find_adb(a), rates, ctxs, "install", a.tag)
    if rows[0]["status"] == "error":
        return rows[0]["code"]
    return do_jobs(a, jobs, rows, jobs[0].question if jobs else "")


def cmd_anchor(a, rates, ctxs):
    cfg = ad.load_config(a.apps, a.app)
    if cfg["kind"] != "patch":
        raise Fail(f"{a.app} is not a patches app; only those have an anchor", 2)
    adb = find_adb(a)
    if not adb:
        raise Fail("no adb device: the anchor is the installed build", 2)
    if not confirm(f"Set the {a.app} anchor on {cfg['patches']} to the installed build at {a.url}?"):
        log("  cancelled; nothing changed")
        return 0
    ap.set_anchor(adb, cfg["package"], cfg["patches"], a.app, a.url)
    return 0


def cmd_apply(a, rates, ctxs):
    banner("Patch")
    p = ap.load(a.file, a.identity)
    repo = None
    if p.app and not a.no_anchor and not a.no_install:
        try:
            cfg = ad.load_config(a.apps, p.app)
            repo = cfg["patches"] if cfg["kind"] == "patch" else None
        except Fail:
            pass
    adb = None if (a.no_install and a.seed_apk) else find_adb(a)
    pl = ap.prepare(p, adb, a.seed_apk, a.dir, a.no_install)
    if pl is None:
        log("  nothing to do" + (f" (apd anchor {p.app} URL asserts it as the anchor)" if repo else ""))
        return 0
    steps = list(pl.steps)
    if not a.no_install:
        steps.append("install it")
        if repo:
            steps.append(f"assert the install and move the {p.app} anchor on {repo}")
    if not confirm(", ".join(steps).capitalize() + "?"):
        log("  declined; nothing changed")
        return 0
    final = ap.execute(p, pl, adb, a.no_install, rates)
    print(final, flush=True)
    if a.no_install:
        return 0
    if repo:
        ap.set_anchor(adb, p.pkg, repo, p.app, p.tg["url"], p.tg["sha256"], p.tg["versionCode"])
    ad.delete_files(ap.cleanup_files(p, final), "Leftover files", "Delete the built APK and the patch file")
    return 0


VERBS = {"check": cmd_check, "update": cmd_update, "install": cmd_install, "anchor": cmd_anchor, "apply": cmd_apply}


def parse_args(argv):
    here = os.path.dirname(os.path.realpath(__file__))
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--serial", help="adb serial (default: ANDROID_SERIAL, the loopback device, or the only one)")
    common.add_argument("--dir", default=os.environ.get("APKDELTA_APKS") or os.path.expanduser("~/dev/apkdelta/apks"),
                        help="cache root (default: %(default)s)")
    common.add_argument("--apps", default=os.environ.get("APKDELTA_APPS") or os.path.join(here, "apps"),
                        help="config directory (default: %(default)s)")
    common.add_argument("--identity", default=os.environ.get("APKPATCH_AGE_KEY")
                        or os.path.expanduser("~/.config/apkdelta/age-key.txt"),
                        help="age identity for encrypted patches (default: %(default)s)")
    common.add_argument("--patches", default=os.path.expanduser("~/dev/apkdelta/patches"), help=argparse.SUPPRESS)
    common.add_argument("--api", default=os.environ.get("APKDELTA_API") or "https://api.github.com",
                        help=argparse.SUPPRESS)
    how = argparse.ArgumentParser(add_help=False)
    g = how.add_mutually_exclusive_group()
    g.add_argument("--full", action="store_true", help="full download, no delta")
    g.add_argument("--delta", action="store_true",
                   help="use a delta even when the cost model prefers a full download, or after a recorded failure")
    act = argparse.ArgumentParser(add_help=False)
    act.add_argument("--dry-run", action="store_true", help="show the plan and stop")
    act.add_argument("--no-install", action="store_true", help="download (and rebuild) and verify only")

    top = argparse.ArgumentParser(prog="apd", description="Check, update and install APKs over a constrained "
                                  "connection (range deltas or binary patches).")
    top.add_argument("--version", action="version", version=f"apd {APP_VERSION} ({REVISION_DATE})")
    sub = top.add_subparsers(dest="verb", required=True, metavar="verb")
    p = sub.add_parser("check", parents=[common, how], help="installed vs latest; no prompts; exit 100 if updates")
    p.add_argument("names", nargs="*", metavar="app", help="default: all configured apps")
    p = sub.add_parser("update", parents=[common, how, act], help="update apps with an update; one prompt")
    p.add_argument("names", nargs="*", metavar="app", help="default: all configured apps")
    p = sub.add_parser("install", parents=[common, how, act], help="install a release (default: the latest)")
    p.add_argument("app")
    p.add_argument("tag", nargs="?", help="release tag (default: latest, which needs the network)")
    p = sub.add_parser("anchor", parents=[common], help="patches app: anchor CI to the installed build")
    p.add_argument("app")
    p.add_argument("url", help="archive URL of the installed build")
    p = sub.add_parser("apply", parents=[common], help="rebuild and install from a local patch file")
    p.add_argument("file", help=".apkpatch or .apkpatch.age file")
    p.add_argument("--no-install", action="store_true", help="rebuild and verify only")
    p.add_argument("--no-anchor", action="store_true", help="do not move the anchor after the install")
    p.add_argument("--seed-apk", action="append", default=[], help="read the seed from local split APK(s), not adb")
    a = top.parse_args(argv)
    for k, v in (("full", False), ("delta", False), ("dry_run", False), ("no_install", False)):
        if not hasattr(a, k):
            setattr(a, k, v)
    return a


def main(argv=None):
    try:
        a = parse_args(argv)
        log(colored(f"apd {APP_VERSION} ({REVISION_DATE})  {a.verb}  started {ad.utcnow()}", "1"))
        rates, ctxs = ad.Rates(a.dir), []
        try:
            return VERBS[a.verb](a, rates, ctxs)
        finally:
            for ctx in ctxs:
                rates.learn(ctx.get("remote"), ctx.get("seed"))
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
