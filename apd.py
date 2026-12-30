#!/usr/bin/env python3
"""apd - check, upgrade and install APKs over a constrained connection (koedx/apkdelta).

Verbs (aliases):
  list    (l, ls)   [app ...]           configured apps: kind, source, installed build, cached tags; offline
  check   (c)       [app ...]           installed vs target, full vs delta size; no prompts; exit 100 if any
  upgrade (u, up)   [app ...]           upgrade apps that have an update: a numbered menu (no names) or [y/N]
  install (i)       <app> [tag] | FILE  a given release, a first install, the latest, or a local .apkpatch(.age)
  anchor  (a)       <app> [url]         patches app: report the installed build to CI, which patches from it

Each app (apps/<app>.toml) is updated one way: range deltas against GitHub release assets (apkdelta.py),
or binary patches staged by CI (apkpatch.py). Logs go to stderr. stdout: the path of each verified APK
(list: the app names; check: the names of apps with an update). Exit codes: 0 ok (also a declined prompt), 1 install failed,
2 preflight or usage, 3 network, 4 verification, 100 check found an update, 130 interrupted. A batch
reports the first failure's code. Design: docs/design.md.
"""
import argparse, os, re, sys, types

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
    """One app's line in the summary: sizes in bytes (None when not planned), via: delta, full, cached or patch."""
    return dict(app=name, status="unknown", installed="", latest="", transfer="", note="",
                full=None, fetch=None, via="")


def show_installed(inst):
    log(f"  installed : {inst['name'] or '?'} (versionCode {inst['code'] if inst['code'] is not None else '?'}), "
        f"base.apk {mb(inst['size'])}")


# ---------------------------------------------------------------- release apps (range deltas, release patches)

def plan_patch(a, rel, inst, adb, rates, remote, left, appdir):
    """The release's patch for the installed build when it beats a full download (or with --delta), else None.
    Logs why. Uses no network: the patch is matched by name, so a range delta is planned only without one."""
    patch = ap.pick_release_patch(rel, inst, adb)
    if not patch:
        if rel["patches"]:
            log(f"  patch     : none of the release's {len(rel['patches'])} is made from the installed build")
        return None
    patch["token"] = remote.token
    log(f"  patch     : {clean(patch['name'])} ({mb(patch['size'])}) is made from the installed build")
    worth, reason = ad.release_patch_verdict(patch["size"], rel["size"], left, rates.current(remote)[0])
    if not worth and not a.delta:
        log(f"  verdict   : patch not used: {reason}")
        return None
    log(f"  verdict   : patch: {reason}")
    probe = appdir
    while not os.path.exists(probe):
        probe = os.path.dirname(probe)
    need, free = ap.release_patch_space(rel, patch, inst), ad.shutil.disk_usage(probe).free
    if free < need:
        warn(f"patch not used: it needs {mb(need)} of free space, {mb(free)} is free")
        return None
    return patch


def use_patch(rel, patch, final, inst, adb, rates, part, state):
    """Build the APK from its patch. False (failure recorded) when the patch cannot be used, so the caller
    falls back; a network failure is raised, because a rerun resumes the patch."""
    try:
        ap.apply_release_patch(rel, patch, final, inst, adb, rates)
    except Fail as e:
        if e.code != 4 and not isinstance(e, SeedFail):
            raise
        warn(f"the patch failed ({e}); falling back")
        state.record(rel["tag"], f"release patch failed: {e}")
        return False
    if part.have or part.note:
        part.discard()              # an earlier partial download of this APK
    state.clear()
    return True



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
            row["installed"] = clean(inst["name"] or "?")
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
            row["status"] = "current"
            row["installed"] += f" ({clean(info['tag'])})"
        elif hit:
            row["status"] = "update"
            row["installed"] += f" ({clean(hit['tag'])})"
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
    if mode == "upgrade" and row["status"] not in UPDATES:
        row["note"] = {"absent": f"apd install {name}", "unknown": "no adb device"}.get(row["status"], "")
        return row, None

    # ---- plan
    banner(f"Transfer plan {name}")
    first = not inst
    final = cached["path"] if cached else os.path.join(ad.tag_dir(appdir, rel["tag"]), rel["name"])
    segs = remote = part = state = patch = None
    certs, ctx = {}, {}
    if cached:
        row.update(transfer="cached", full=info["size"], fetch=0, via="cached")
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
        new = None
        if inst and not a.full and (a.delta or not state.failure()):
            patch = plan_patch(a, rel, inst, adb, rates, remote, size - part.have, appdir)
        if not patch:
            segs, why, new = ad.decide(a, rel, remote, adb, inst and inst["path"], part, state, rates, ctx,
                                       need_zip=first and mode != "check")
        if first and new:
            certs = ad.signer_certs(remote, *new)
        if part.have:
            log(f"  resume    : {mb(part.have)} already in {part.path}")
        left = size - part.have
        if patch:
            fetch = patch["size"]
            log("  mode      : patch")
            log(f"  download  : {mb(fetch)}, then a rebuild on this device from the installed APK")
            log(f"  bandwidth : {ad.savings(fetch, size)}")
            log(f"  fallback  : range delta or full download (up to {mb(left)}), planned only if the patch fails")
            row.update(transfer=f"patch {mb(fetch)} of {mb(size)}", full=size, fetch=fetch, via="patch")
        elif segs:
            todo = ad.trim(segs, part.have)
            copy = sum(e - s for k, s, e, _ in todo if k == "copy")
            fetch = left - copy
            log("  mode      : delta")
            log(f"  from seed : {mb(copy)} in {sum(k == 'copy' for k, *_ in todo)} segment(s)")
            log(f"  download  : {mb(fetch)} in {sum(k == 'fetch' for k, *_ in todo)} range request(s)")
            log(f"  bandwidth : {ad.savings(fetch, size)}")
            log(f"  fallback  : full download of up to {mb(size)} if the delta fails")
            row.update(transfer=f"delta {mb(fetch)} of {mb(size)}", full=size, fetch=fetch, via="delta")
        else:
            fetch = left
            log(f"  mode      : full download ({why})")
            log(f"  download  : {mb(fetch)} of {mb(size)}")
            if part.have:
                log(f"  fallback  : full download of {mb(size)} if the resumed file fails verification")
            row.update(transfer=f"full {mb(fetch)}", full=size, fetch=fetch, via="full")
        if remote.requests:
            log(f"  planning used {mb(remote.bytes)} of network in {remote.requests} request(s)")
        log(f"  save to   : {final}")
    if mode == "check":
        log(f"  run       : apd {'install' if row['status'] == 'absent' else 'upgrade'} {name}")
        return row, None
    if not a.no_install:
        log(f"  install   : adb -s {adb.serial} install -r" if adb else
            "  install   : no usable adb device right now; it is looked for again after the download")
    if first:
        ad.show_certs(certs)
        if not certs and not a.no_install:
            raise Fail("not installing: first install (or unknown state) without a readable signing certificate", 4)

    def run(job):
        if patch and use_patch(rel, patch, final, inst, adb, rates, part, state):
            pass
        elif not cached:
            plan = segs
            if patch:
                plan, why, _ = ad.decide(a, rel, remote, adb, inst["path"], part, state, rates, ctx, retry=True)
                log(f"  mode      : {'range delta' if plan else f'full download ({why})'}")
            ad.transfer(rel, final, part, plan, ctx.get("seed"), remote, state)
            if patch and not state.failure():       # a range delta that worked does not clear a patch failure
                state.record(rel["tag"], "release patch failed")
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
        raise Fail(f"{name} is updated only by staged patches (apd upgrade {name}); for a first install, "
                   f"adb install the archive APK, then apd anchor {name}", 2)
    if not adb:
        log("  status    : unknown (no adb device to read the installed versionCode)")
        row["note"] = "no adb device"
        return row, None
    inst = ad.installed_info(adb, pkg)
    if not inst:
        log(f"  installed : no ({pkg} is not installed)")
        log(f"  status    : {STATUS_TEXT['absent']}; adb install the archive APK, then apd anchor {name}")
        row["status"], row["installed"] = "absent", "-"
        return row, None
    show_installed(inst)
    vc = inst["code"]
    if vc is None:
        raise Fail(f"could not read the versionCode of {pkg}", 2)
    row["installed"] = f"{clean(inst['name'] or '?')} ({vc})"
    series = ad.patch_series(a.api, repo, name)
    log(f"  staged    : " + (", ".join(clean(r["tag"]) for r in series) or f"none on {repo}"))
    if series:
        row["latest"] = str(series[0]["dst"])
    staged = next((r for r in series if r["src"] == vc), None)
    if not staged:
        if series and series[0]["dst"] == vc:
            row["status"] = "current"
            log(f"  status    : {STATUS_TEXT['current']} (the staged patches' target is installed)")
            return row, None
        row["note"] = f"no patch from {vc}"
        log(f"  status    : unknown: " + (f"no staged patch starts at the installed versionCode {vc}" if series
                                          else "nothing staged (up to date, or the workflow has not run)"))
        if mode == "check" or a.no_install:
            log(f"  run       : apd upgrade {name}  (asks CI for a patch from the installed build)")
            return row, None

        def ask(job):
            ap.keepalive(repo, name)
            ap.set_anchor(adb, pkg, repo, name)
            log(f"  asked. CI needs about 5 minutes, longer during its daily run; then: apd upgrade {name}")

        what = f"ask {repo} for a patch from the installed build {vc}"
        return row, Job(name, f"{name}: {what} (no download now)", ask, f"{what.capitalize()}?")
    row["status"], row["latest"] = "update", str(staged["dst"])
    log(f"  status    : {STATUS_TEXT['update']}: versionCode {vc} -> {staged['dst']}")
    row["transfer"] = f"patch {mb(staged['size'])}" + (f" of {mb(staged['full'])}" if staged["full"] else "")
    row.update(full=staged["full"], fetch=staged["size"], via="patch")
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
        log(f"  run       : apd upgrade {name}")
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
        final = ap.execute(p, pl, adb, a.no_install, rates, a.reopen)
        if not a.no_install:
            ap.set_anchor(adb, pkg, repo, name, p.tg["url"], p.tg["sha256"], p.tg["versionCode"])
            job.cleanup = ap.cleanup_files(p, final)
        return final

    steps = "download the patch, rebuild" + ("" if a.no_install else f", install, report it to {repo}")
    label = f"{name} {vc} -> {staged['dst']}: {row['transfer']} ({steps})"
    return row, Job(name, label, run, f"{steps.capitalize()} for {name}?")


# ---------------------------------------------------------------- batch

def find_adb(a, need=False):
    """The adb device. need: the verb can't work without one, so guide the user or stop; otherwise go on
    without it (None) and say why."""
    banner("Device")
    if need:
        return ad.need_adb(a.serial)
    try:
        return ad.Adb(a.serial)
    except SeedFail as e:
        warn(f"installed state unknown: {e}")
        return None


def plannable(a, names, kinds=("release", "patch")):
    """Whether any of these apps has a usable config of these kinds: a mistyped name is reported as such,
    without asking for an adb device first."""
    for name in names:
        try:
            if ad.load_config(a.apps, name)["kind"] in kinds:
                return True
        except Fail:
            pass                                        # survey reports it
    return False


def survey(a, names, adb, rates, ctxs, mode, tag=None):
    """mode: check, upgrade or install."""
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
    """One line per app: status, installed, target, full and fetch sizes, saving, method (or a note)."""
    banner(f"Summary {ad.utcnow()}")
    head = ("app", "status", "installed", "target", "full", "fetch", "saves", "via")
    lines = []
    for r in rows:
        planned = r["fetch"] is not None
        saves = (f"{100 * (1 - r['fetch'] / r['full']):.0f}%" if planned and r["full"] else "")
        cells = (clean(r["app"]), r["status"], r["installed"], r["latest"],
                 mb(r["full"]) if planned and r["full"] else "", mb(r["fetch"]) if planned else "", saves,
                 r["via"] if planned else clean(r["note"] or (r["transfer"] if r["status"] == "error" else "")))
        lines.append((r, cells))
    w = [max(len(head[k]), *(len(c[k]) for _, c in lines)) for k in range(len(head) - 1)]
    right = (4, 5, 6)                                   # sizes and saving line up on the right

    def fmt(cells):
        out = [c.rjust(w[k]) if k in right else c.ljust(w[k]) for k, c in enumerate(cells[:-1])]
        return ("  " + "  ".join(out) + "  " + cells[-1]).rstrip()

    log(colored(fmt(head), "1"))
    for r, cells in lines:
        color = {"current": "32", "error": "31"}.get(r["status"], "33" if r["status"] in UPDATES else "0")
        log(colored(fmt(cells), color))


def first_error(rows):
    errors = [r for r in rows if r["status"] == "error"]
    if errors:
        log(colored(f"\n  {len(errors)} app(s) failed; exit {errors[0]['code']}", "31"))
        return errors[0]["code"]
    return 0


def parse_selection(text, n):
    """Menu answer to 0-based indexes: "1 3", "2-4", "1,3"; all tokens "^N" means everything but those.
    None if it cannot be read."""
    tokens = text.replace(",", " ").split()
    neg = [t.startswith("^") for t in tokens]
    if not tokens or (any(neg) and not all(neg)):
        return None
    chosen = set()
    for t in tokens:
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", t.lstrip("^"))
        if not m:
            return None
        lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
        if not 1 <= lo <= hi <= n:
            return None
        chosen.update(range(lo - 1, hi))
    return sorted(set(range(n)) - chosen) if all(neg) else sorted(chosen)


def pick(jobs):
    """The batch's one confirmation when no apps were named: Enter = all, numbers or ranges = those,
    ^N = all but those, n = none. EOF or three unreadable answers mean none."""
    log()
    log(colored("Upgrade which? Enter = all, 1 3 or 2-4 = those, ^2 = all but 2, n = none", "31"))
    for _ in range(3):
        print("> ", end="", file=sys.stderr, flush=True)
        line = sys.stdin.readline()
        if not line:
            return []
        if not sys.stdin.isatty():
            log(line.strip())
        answer = line.strip().lower()
        if answer == "":
            return list(jobs)
        if answer in ("n", "no", "none", "q"):
            return []
        sel = parse_selection(answer, len(jobs))
        if sel is not None:
            return [jobs[k] for k in sel]
        warn(f"could not read {clean(answer)!r}; numbers 1-{len(jobs)}, ranges like 1-3, ^N to exclude")
    return []


def do_jobs(a, jobs, rows, question=None):
    """One confirmation for the batch: the [y/N] question, or the numbered menu when question is None.
    Then each chosen job; a failing job does not stop the others. One more prompt offers the files the
    batch left behind (older cached APKs, built APKs and patch files)."""
    if not jobs:
        log("\n  nothing to do")
        return first_error(rows)
    banner("Batch")
    for n, j in enumerate(jobs, 1):
        log(f"  {n:>2}  {j.label}")
    if a.dry_run:
        log("\n  --dry-run: stopping; nothing was written")
        return first_error(rows)
    chosen = pick(jobs) if question is None else (jobs if confirm(question) else [])
    if not chosen:
        log("  nothing chosen; nothing changed")
        return first_error(rows)
    byname = {r["app"]: r for r in rows}
    leftovers = []
    for j in chosen:
        banner(f"Upgrade {clean(j.app)}")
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

def cmd_list(a, rates, ctxs):
    """Configured apps and what is installed and cached. Uses no network (adb is the local device);
    a broken config is shown as a row, not fatal."""
    names = a.names or ad.list_apps(a.apps)
    if not names:
        log(f"no configured apps in {a.apps}")
        return 2
    adb = find_adb(a)
    banner(f"Apps {ad.utcnow()}")
    head = ("app", "kind", "source", "installed", "cached")
    rows, bad = [], 0
    for name in names:
        try:
            cfg = ad.load_config(a.apps, name)
        except Fail as e:
            rows.append((clean(name), "?", clean(str(e)), "", ""))
            bad += 1
            continue
        patch = cfg["kind"] == "patch"
        inst = "?"
        if adb:
            try:
                path = adb.installed_apk(cfg["package"])
                if path:
                    vname, vcode = adb.version(cfg["package"])
                    inst = f"{clean(vname or '?')} ({vcode if vcode is not None else '?'})"
                else:
                    inst = "-"
            except SeedFail as e:
                warn(f"{name}: installed state unknown: {e}")
        n = None if patch else len(ad.cached_tags(os.path.join(os.path.abspath(a.dir), name)))
        rows.append((clean(name), cfg["kind"], cfg["patches"] if patch else cfg["repo"], inst,
                     "" if n is None else (f"{n} tag" + ("" if n == 1 else "s") if n else "-")))
    w = [max(len(head[k]), *(len(r[k]) for r in rows)) for k in range(len(head) - 1)]
    fmt = lambda cells: ("  " + "  ".join(c.ljust(w[k]) for k, c in enumerate(cells[:-1])) + "  " + cells[-1]).rstrip()
    log(colored(fmt(head), "1"))
    for r in rows:
        log(colored(fmt(r), "31" if r[1] == "?" else "0"))
    for r in rows:
        if r[1] != "?":
            print(r[0])
    return 2 if bad else 0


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


def cmd_upgrade(a, rates, ctxs):
    names = a.names or ad.list_apps(a.apps)
    if not names:
        log(f"no configured apps in {a.apps}")
        return 2
    rows, jobs = survey(a, names, find_adb(a, plannable(a, names)), rates, ctxs, "upgrade")
    summary(rows)
    if not a.names:
        return do_jobs(a, jobs, rows)
    if len(jobs) == 1:
        return do_jobs(a, jobs, rows, jobs[0].question)
    return do_jobs(a, jobs, rows, f"Upgrade these {len(jobs)} apps"
                   f"{' (download only, no install)' if a.no_install else ''}?")


def is_patch_file(arg):
    """A path (as in `apt install ./x.deb`) or a patch file name means a local patch, not an app."""
    return "/" in arg or arg.endswith((".apkpatch", ".apkpatch.age"))


def cmd_install(a, rates, ctxs):
    if is_patch_file(a.app):
        if a.tag or a.full or a.delta:
            raise Fail("a local patch file takes no tag, --full or --delta", 2)
        return install_patch_file(a, rates)
    if a.seed_apk or a.no_anchor:
        raise Fail("--seed-apk and --no-anchor apply only to a local patch file", 2)
    need = not a.no_install and plannable(a, [a.app], ("release",))
    rows, jobs = survey(a, [a.app], find_adb(a, need), rates, ctxs, "install", a.tag)
    if rows[0]["status"] == "error":
        return rows[0]["code"]
    return do_jobs(a, jobs, rows, jobs[0].question if jobs else "")


def cmd_anchor(a, rates, ctxs):
    cfg = ad.load_config(a.apps, a.app)
    if cfg["kind"] != "patch":
        raise Fail(f"{a.app} is not a patches app; only those have an anchor", 2)
    adb = find_adb(a, need=True)            # the anchor is the installed build
    if not confirm(f"Report the installed {a.app} build to {cfg['patches']} and start its patch workflow?"):
        log("  cancelled; nothing changed")
        return 0
    ap.set_anchor(adb, cfg["package"], cfg["patches"], a.app, a.url)
    return 0


def install_patch_file(a, rates):
    banner("Patch")
    p = ap.load(a.app, a.identity)
    repo = None
    if p.app and not a.no_anchor and not a.no_install:
        try:
            cfg = ad.load_config(a.apps, p.app)
            repo = cfg["patches"] if cfg["kind"] == "patch" else None
        except Fail:
            pass
    adb = None if (a.no_install and a.seed_apk) else find_adb(a, need=True)
    pl = ap.prepare(p, adb, a.seed_apk, a.dir, a.no_install)
    if pl is None:
        log("  nothing to do" + (f" (apd anchor {p.app} reports it to CI)" if repo else ""))
        return 0
    if a.dry_run:
        log("\n  --dry-run: stopping before the rebuild")
        return 0
    steps = list(pl.steps)
    if not a.no_install:
        steps.append("install it")
        if repo:
            steps.append(f"assert the install and report it to {repo}")
    if not confirm(", ".join(steps).capitalize() + "?"):
        log("  declined; nothing changed")
        return 0
    final = ap.execute(p, pl, adb, a.no_install, rates, a.reopen)
    print(final, flush=True)
    if a.no_install:
        return 0
    if repo:
        ap.set_anchor(adb, p.pkg, repo, p.app, p.tg["url"], p.tg["sha256"], p.tg["versionCode"])
    ad.delete_files(ap.cleanup_files(p, final), "Leftover files", "Delete the built APK and the patch file")
    return 0


VERBS = {"list": cmd_list, "check": cmd_check, "upgrade": cmd_upgrade, "install": cmd_install, "anchor": cmd_anchor}
ALIASES = {"list": ["l", "ls"], "check": ["c"], "upgrade": ["u", "up"], "install": ["i"], "anchor": ["a"]}   # never reassigned


def top_parser():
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
    opening = act.add_mutually_exclusive_group()
    opening.add_argument("--open", dest="reopen", action="store_const", const="always",
                         help="open the app after installing (default: only if it was running)")
    opening.add_argument("--no-open", dest="reopen", action="store_const", const="never",
                         help="don't open the app after installing")

    top = argparse.ArgumentParser(prog="apd", description="Check, upgrade and install APKs over a constrained "
                                  "connection (range deltas or binary patches).")
    top.add_argument("--version", action="version", version=f"apd {APP_VERSION} ({REVISION_DATE})")
    sub = top.add_subparsers(dest="verb", required=True, metavar="verb")

    def verb(name, parents, help):
        p = sub.add_parser(name, aliases=ALIASES[name], parents=parents, help=help)
        p.set_defaults(cmd=name)            # the full verb, whichever alias was typed
        return p

    p = verb("list", [common], "configured apps: kind, source, installed build, cached tags; offline")
    p.add_argument("names", nargs="*", metavar="app", help="default: all configured apps")
    p = verb("check", [common, how], "installed vs target, full vs delta size; no prompts; exit 100 if updates")
    p.add_argument("names", nargs="*", metavar="app", help="default: all configured apps")
    p = verb("upgrade", [common, how, act], "upgrade apps with an update: numbered menu, or [y/N] for named apps")
    p.add_argument("names", nargs="*", metavar="app", help="default: all configured apps, chosen from a menu")
    p = verb("install", [common, how, act], "a release (default: the latest), or a local patch file")
    p.add_argument("app", help="app name, or a .apkpatch / .apkpatch.age file (a path with / or that suffix)")
    p.add_argument("tag", nargs="?", help="release tag (default: latest, which needs the network)")
    p.add_argument("--no-anchor", action="store_true", help="patch file: do not report the install to CI")
    p.add_argument("--seed-apk", action="append", default=[],
                   help="patch file: read the seed from local split APK(s), not adb")
    p = verb("anchor", [common], "patches app: report the installed build to CI, which patches from it")
    p.add_argument("app")
    p.add_argument("url", nargs="?", help="its archive URL (default: CI finds it by versionCode)")
    return top


def parse_args(argv):
    a = top_parser().parse_args(argv)
    for k, v in (("full", False), ("delta", False), ("dry_run", False), ("no_install", False),
                 ("seed_apk", []), ("no_anchor", False), ("tag", None), ("reopen", None)):
        if not hasattr(a, k):
            setattr(a, k, v)
    return a


def main(argv=None):
    try:
        a = parse_args(argv)
        log(colored(f"apd {APP_VERSION} ({REVISION_DATE})  {a.cmd}  started {ad.utcnow()}", "1"))
        rates, ctxs = ad.Rates(a.dir), []
        try:
            return VERBS[a.cmd](a, rates, ctxs)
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
