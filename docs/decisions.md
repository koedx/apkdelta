# Decisions (append-only)

## 2026-11-29T06:27Z — apkdelta generalizes filen_delta
What: New public repo; stdlib Python plus a thin fish function; one TOML file per app; command `apkdelta <app> [tag]` with --dry-run, --full, --no-install; assets without a SHA-256 digest are refused; first install shows the signing certificate; pruning is offered, never automatic. Not in v1: private repos, split APKs, zip64 delta, Actions artifacts. Ported from koedx/filen-apk-armv7 spec 17.
Why: Plan confirmed by the user (handover of 2026-11-28T06:13Z).
Supersedes: nothing.

## 2026-11-29T06:27Z — One Python process owns the prompt and the install
What: The plan, the single [y/N], the transfer, the install and the prune prompt are all in apkdelta.py.
Why: One confirmation has to sit between planning and download.
Supersedes: filen_delta's split (Python downloads, fish prompts and installs).

## 2026-11-29T06:27Z — Cache is apks/<app>/<tag>/<asset>
What: One directory per tag, sidecar format unchanged.
Why: Asset names are configurable globs, so a flat <tag>-<asset> name is ambiguous.
Supersedes: filen_delta's flat cache.

## 2026-11-29T06:27Z — A partial file is a resumable prefix; bad ones are removed
What: .part.json records the target and seed use; delta and full resume the same .part; failed verification deletes it, with one in-run full retry when seed bytes or an earlier partial were involved. A mid-assembly seed failure keeps the bytes before the failing segment.
Why: Fixes the refetch-on-rerun and reuse-a-bad-file bugs, and saves bandwidth.
Supersedes: filen_delta keeping a failed .part for inspection and discarding all assembled bytes on seed failure.

## 2026-11-29T06:27Z — What counts as a failed delta
What: A mid-assembly seed read failure or a verification failure of a file holding seed bytes. Not network errors or planning problems. A new --delta flag retries; success clears the record.
Why: "One failed delta defaults the app to full" needs a definition and a way back.
Supersedes: nothing.

## 2026-11-29T06:27Z — Stricter device choice and planning errors
What: Only loopback names are preferred over other devices; otherwise a sole device, else an error. ANDROID_SERIAL is honoured. A network error while planning stops the run.
Why: filen_delta preferred any ...:5555 entry, which could be another tablet; and a dropped connection should not turn into an offer to download everything.
Supersedes: filen_delta's device preference and its fallback to a full plan on planning network errors.

## 2026-12-01T10:18Z — Merge 0.1.0 into main
What: v0.1.0-port is fast-forwarded into main after tablet tests 1-5. Test 4 passed in two parts: a real interrupt and resume, then completion and verification from a partial cut from a verified APK. First install and pruning stay UNVERIFIED.
Why: The user approved merging once the resume check passed.
Supersedes: nothing.

## 2026-12-01T23:20Z — Private repos through a GitHub token (0.2.0)
What: `private = true` in an app config makes apkdelta read releases with a token from APKDELTA_TOKEN, GH_TOKEN, GITHUB_TOKEN or `gh auth token`, and download through the API asset URL. The token is sent only to the API host, looked up only when the network is needed, and never logged. First user: koedx/tbdm (apps/tbdm.toml).
Why: The user chose private-repo support over making tbdm public (2026-12-01).
Supersedes: "Private repos" under Not in v1.

## 2026-12-01T22:58Z — Per-app cache directory
What: An app config may set `cache`, the app's cache directory (tbdm: `~/dev/tbdm/apk`). `--dir` / `APKDELTA_APKS` still set one root for all apps and win when given; otherwise the default stays `~/dev/apkdelta/apks/<app>`.
Why: The user keeps each project's non-git files, APKs included, in `~/dev/<project>/`.
Supersedes: the single cache root in "Cache is apks/<app>/<tag>/<asset>".

## 2026-12-02T09:20Z — One central APK cache
What: Every app's APKs live in `~/dev/apkdelta/apks/<app>`; the per-app `cache` key is removed and tbdm uses the central cache.
Why: User chose central (2026-12-02): the cache is re-downloadable and holds apkdelta's own partials, digests and failure records, so one tool owns, prunes and space-checks it in one place.
Supersedes: Per-app cache directory (2026-12-01T22:58Z).

## 2026-12-02T09:37Z — Elapsed counter during `adb install` (0.2.1)
What: The install step runs adb as a child process and shows a live elapsed counter (one redrawn line per second on a terminal, a plain line every 10 s otherwise). adb's own output is held and printed after it ends, followed by the total time.
Why: `adb install` prints nothing between "Performing Streamed Install" and "Success", so a long wait looked like a hang. The user chose the counter (2026-12-02) over piping the APK into `pm install` for a byte bar.
Supersedes: nothing.

## 2026-12-02T09:49Z — Merge 0.2.1 into main
What: install-counter is fast-forwarded into main after the tablet test (cached run 8 reinstall, live counter seen, install 0:24).
Why: The user confirmed the counter ticked live and approved the merge.
Supersedes: nothing.

## 2026-12-02T09:58Z — First install and pruning verified on the tablet
What: Both are moved out of UNVERIFIED into the verified table (tests 7 and 8, from the 2026-12-02T09:26Z run8 reinstall).
Why: The user's tablet output showed the first-install path, the certificate display and the pruning prompt working against the real adb.
Supersedes: nothing.

## 2026-12-04T07:35Z — tbdm is public, no token for it
What: apps/tbdm.toml no longer sets `private = true`: koedx/tbdm is public (tbdm D-042). Private-repo support stays for other apps.
Why: The user made tbdm public so tbdm's in-app updater needs no token.
Supersedes: tbdm as the private-repo example in "Private repos through a GitHub token (0.2.0)".

## 2026-12-06T06:29Z — amvc is public; release conventions written down
What: apps/amvc.toml no longer sets `private = true`: koedx/amvc is public (amvc D-064). design.md gains "Release conventions": dev pre-releases, stable `vX.Y.Z` releases that promote the tested dev build's APKs, the version bump after a stable tag (enforced by app CI), digests, and the order the in-app updater uses. apkdelta's own behaviour is unchanged.
Why: The user decided (2026-12-06, softfog D-003) that shipped apps update from stable releases by default with a hidden dev channel, and that release rules live in apkdelta's docs for softfog and the apps to link.
Supersedes: amvc as a private repo (D-062 in amvc; the private setup of 2026-12-04 here).

## 2026-12-08T06:20Z — Binary patches for apps that ranges cannot help (apkpatch 0.2.0, patchgen)
What: New `apkpatch.py` and `patchgen/` (recipe, generator, Firefox Nightly CI driver, reusable workflow). Patches rebuild the target byte-exactly from the installed app's entries with zstd deltas and stock-zlib recompression; a separate repo, koedx/apkdelta-patches, stages one patch from the anchored build to the newest Nightly, daily at 06:17 UTC.
Why: Range deltas fetched 83-99% of Firefox Nightly (every large entry changes per build). A content-level patch was 62.0 MB against 136.8 MB for 161.0a1 (Play install) to 164.0a1, and 32.9 MB for a 36 h archive-to-archive gap at zstd -19. The user chose a separate repo, an anchor in a repo variable (no audit trail needed), and one rolling patch anchored to the installed build rather than a ladder of back-builds.
Supersedes: nothing.

## 2026-12-08T06:20Z — Bandwidth line (apkdelta 0.3.0)
What: Plans and final summaries print the bytes used against the full APK size and the saving (design.md "Bandwidth line").
Why: The user asked that every tool flag the bandwidth saved.
Supersedes: nothing.

## 2026-12-08T06:20Z — Prefer single upstream APKs over Play/Aurora splits
What: Apps are installed from the developer's own single APK (GitHub release asset, archive.mozilla.org) so the installed file is an exact seed; certificates are checked before switching source.
Why: User preference (2026-12-07); a Play install forces AAB-based seeds and leaves Play-converted resources with no usable seed.
Supersedes: nothing.

## 2026-12-08T07:20Z — Worth-it gate: delta only when cheaper than a full download (apkdelta 0.4.0, apkpatch 0.3.0)
What: A cost model decides delta or full (design.md "Worth-it gate"): seed copies cheaper to fetch are coalesced into ranges, then the delta must fetch at most 90% of the remaining bytes and save more time than its extra requests and adb reads cost. Download time counts 2x. Rates are measured per run and kept as a moving average in `<cache root>/rates.json`; `APKDELTA_RATES` pins them; `--delta` forces a delta. apkpatch shows the same verdict for a staged patch and warns when a full download looks cheaper.
Why: The user asked for a "juice not worth the squeeze" threshold: assembling from a seed with a dozen or more range requests to save a few MB can cost more time than it saves. Precedents: apt's PDiffs FileLimit/SizeLimit and dnf's deltarpm_percentage (default 75). The share limit is 90% rather than 75% because copying seed bytes is cheap here (no recompression, unlike deltarpm), and the time gate already covers overhead. The link is not metered but is shared, so each downloaded second weighs 2x (user, 2026-12-08). Unknown links get slow-link defaults so they lean toward saving bytes.
Supersedes: always using a delta when any seed region is reusable.

## 2026-12-08T08:10Z — Patches are published age-encrypted (apkpatch 0.4.0)
What: patchgen encrypts each patch to the repo variable PATCH_AGE_RECIPIENT and uploads `<tag>.apkpatch.age`; release notes keep only sizes and `target-size:`. There is no unencrypted publish mode. apkpatch decrypts after the digest check with `~/.config/apkdelta/age-key.txt`.
Why: The user chose a public patches repo (free standard runners) with encrypted patches (2026-12-07 plan, approved 2026-12-08). Mozilla's policy allows unaltered copies; a patch is a derived form, so it should not be publicly readable. age is small, packaged in Termux and Ubuntu, and needs no key server.
Supersedes: plain `.apkpatch` assets and the `target-sha256:` / `target-url:` note lines.

## 2026-12-08T09:20Z — Seed reads with dd skip= instead of tail -c + (apkdelta 0.4.1)
What: Seed reads use `dd bs=65536 skip=K count=C` over whole blocks and trim in Python. Default adb call time 0.15 s; rates.json format 2 drops an older file's adb call time.
Why: toybox `tail -c +N` reads and discards N bytes (tail.c has no lseek for `+N`). Tablet timing 2026-12-08T09:01Z of a 64 KiB read from the 151 MB filen APK: tail 0.15 / 0.69 / 1.06 s at offsets 0 / 75 MB / 150 MB; dd 0.16 / 0.14 / 0.13 s; bare `adb exec-out true` 0.11 s. The device's toybox is 0.8.0-android, whose dd predates `iflag=skip_bytes` (toybox commit 0d754b82, 2019-07-09), hence block alignment.
Supersedes: the `tail -c +N | head -c M` seed read (design.md "Delta").

## 2026-12-08T10:05Z — apkdelta --check: report updates without prompts (apkdelta 0.5.0)
What: `apkdelta --check [app ...]` (default: all configured apps) prints, per app, the installed versionName/versionCode, the latest release, a status and what an update would download (the same delta-or-full decision as an install, or the staged patch and its verdict), then a summary. No prompts, no downloads beyond planning. stdout lists apps with an update; exit is the first failed check's code, else 100 if any update, else 0. The installed build is identified by base.apk size and SHA-256 against the 30 recent releases (on-device `sha256sum`, else hashed over adb, only when a size matches). Patch-updated apps get a config of their own (`patches` + `package`, `apps/fenix-nightly.toml`); `find_patch` moved from apkpatch to apkdelta as `patch_series`/`find_patch`, (apkpatch 0.4.1: a staged patch without a digest is now skipped with a warning instead of failing the run), and the delta-or-full logic moved out of `flow` into `decide` so both paths share it. Positional arguments became `names` (one app and a tag, or several apps with `--check`).
Why: Step 2 of the 2026-12-08 plan: see at a glance which apps need an update and how much each would cost, scriptable (exit 100, like `dnf check-update`), before committing bandwidth. Comparing digests is exact where versionCode would need the release APK's binary manifest. A failure wins over 100 so a script never reads a partial check as clean, while the report still covers every app.
Supersedes: nothing (fenix-nightly had no apps/ entry before; apkpatch's own find_patch).

## 2026-12-08T10:14Z — Patch format 2: bsdiff with xz streams; Zucchini later
What: apkpatch's next format replaces zstd --patch-from for changed entries of 1 MiB or more with bsdiff, its control, diff and extra streams each compressed with xz. The applier is plain Python (lzma plus big-int bytewise addition), so the tablet needs no new package or build. Recompressing the current zstd parts with xz is not done. Zucchini (aware of ARM32 ELF and DEX code) is the candidate after that; it needs a native armv7 applier and two fixes to Mozilla's copy (no file range for NOBITS sections, DEX re-enabled). Decide once format 2 has run on the tablet.
Why: Measured (status.md "Patch-format study"): a 12 h Firefox Nightly patch drops from 23.81 MiB to ≈ 14.98 MiB with bsdiff + xz (−37%), and to ≈ 12.40 MiB with Zucchini plus DEX (a further −17%). xz over zstd output gains nothing. Common practice for update patches is a binary diff of uncompressed content, then strong compression (Android OTA bsdiff/imgdiff; Mozilla partial updates: mbsdiff, now Zucchini, with xz). User approved 2026-12-08 ("lgtm").
Supersedes: zstd --patch-from for large entries (2026-12-08T06:20Z "Binary patches" entry), once format 2 ships.

## 2026-12-08T10:55Z — One command, apd, with verbs (apd 0.6.0)
What: `apd` replaces the `apkdelta` and `apkpatch` commands: `check [app ...]`, `update [app ...]`, `install <app> [tag]`, `anchor <app> <url>`, `apply <file>`. The verb always comes first and there is no default verb, so no app name is reserved. `update` surveys every listed app (default: all), plans those with an update by each app's method (range delta or staged patch), asks once for the batch, runs each (a failure does not stop the others), then asks once about leftover files (older cached APKs, built APKs and patch files). `apd.py` is the command line; `apkdelta.py` (range deltas and shared code) and `apkpatch.py` (patches: load, prepare, execute, anchor) have none of their own. One version, apd 0.6.0. The project, repo, cache and config paths keep the name apkdelta. `apd.fish` replaces both fish functions.
Why: The user asked (2026-12-08) whether to fold apkpatch into one tool with verbs; advised and approved. Package managers hide the delta method behind one front end (dnf deltarpm, apt PDiffs), and multi-operation tools use verbs (git, apt, pkg, gh). Verbs over operation switches (pacman `-S`): each verb has its own options and help, and options stay modifiers. The command was shortened following the short-command, descriptive-project convention (ripgrep/`rg`, GitHub CLI/`gh`); `apd` was free on the tablet as a command and as a Termux package (checked 2026-12-08T10:32Z). One prompt per batch follows the user's rule.
Supersedes: the `apkdelta <app> [tag]` and `apkdelta --check` syntax, the `apkpatch` command (`--repo`, `--set-anchor`, PATCH), separate apkdelta/apkpatch versions, the per-install prune prompt and apkpatch's separate download/plan/cleanup prompts.

## 2026-12-09T07:20Z — Progress redraws every second (apd 0.6.1)
What: The progress line is redrawn by a ticker thread once a second on a terminal, also while no bytes arrive; speed is measured over the last 10 s, so the ETA counts down smoothly, and with nothing received for 10 s it reads "stalled". Network reads are 16 KiB instead of 1 MiB. A message logged while a progress line is open (a retry warning) ends that line first; the bar is redrawn below it. Non-terminal output keeps one line per 10%.
Why: On the tablet's ~0.1 MB/s link the line changed only every ~9 s: `Progress.add()` was the only redraw trigger and ran once per 1 MiB read, so the 0.5 s throttle never applied and the download looked hung (user, 2026-12-09).
Supersedes: the add()-driven 0.5 s redraw and the since-start average speed.


## 2026-12-13T08:10Z — Reopen the app after installing it (0.3.0)
What: Before `adb install` apkdelta checks whether the app has a process (`pidof`); after a successful install it opens the app again if it was running (`monkey` with the launcher category). `--open` always opens it, `--no-open` never does.
Why: User request (2026-12-13, tbdm thread): an update closes the app and it has to be reopened by hand. adb may start activities, which an app can't do for itself from the background on Android 10+; the fix belongs in the user's own tool. Only a running app is reopened, so installing something not in use doesn't pull it to the front.

## 2026-12-18T08:40Z — Package-manager verbs, aliases, check table, upgrade menu, fish completions (apd 0.7.0)
What: `update` is renamed `upgrade`; `apply` is folded into `install`, which takes a local `.apkpatch(.age)` when the argument has a `/` or that suffix. Fixed aliases, never reassigned: `c` check, `u`/`up` upgrade, `i` install, `a` anchor; the log and apd's hints use full verbs. `check` (and `upgrade`) end with a table: app, status, installed (versionName with release tag or versionCode), target, full size, bytes to fetch, saving, method. `upgrade` with no app names asks with a numbered menu (Enter = all, numbers, ranges, `^N` to exclude, `n` = none), which is the batch's one confirmation; with names it asks `[y/N]`. `completions/fish/apd.fish` (static, fish's documented `complete` format; offline: apps from the config directory, cached tags from the cache) with a test against the argument parser and fish 4.9.3 behaviour tests.
Why: The user's goal (2026-12-18): manage a set of apps like a package manager for delta updates: list what can be upgraded with current and target version and full vs delta size, then choose which to install. Conventions: `upgrade` vs `update` as in pkg, apt, dnf and brew (`update` refreshes an index, so `apd update` would mean the opposite of `pkg update`); a local file goes through `install` (`apt install ./x.deb`, `dnf install ./x.rpm`); fixed aliases (npm `i`, dnf `in`/`up`, cargo `b`/`r`) rather than prefix matching, which depends on rule order (pkg checks `inf*` before `i*`) and shifts when verbs are added; the numbered menu follows yay/paru; completions are static files when the tool cannot generate them (Python's standard library cannot), checked for drift by a test. The user approved the plan (lgtm, 2026-12-18), including the menu standing in for the one-`[y/N]`-per-batch rule.
Supersedes: the `update` and `apply` verbs and their syntax (2026-12-08T10:55Z); the summary's free-text transfer column; one `[y/N]` for an unnamed batch.

## 2026-12-18T10:20Z — apd is an executable on PATH (apd 0.7.1)
What: `bin/apd`, a POSIX sh launcher (`exec python3 -I <clone>/apd.py "$@"`, clone found through its link or `APKDELTA_HOME`), linked as `~/.local/bin/apd`, replaces the `apd` fish function (`apd.fish` removed). koedx/dotfiles puts `~/.local/bin` on PATH in every fish session (`conf.d/path.fish`).
Why: The user left it to Claude (2026-12-18, "yc"). An executable on PATH is the convention for a CLI and is more portable than a shell function: it works from any shell, scripts, `xargs` and scheduled jobs (a scheduled `apd check` needs it), where a fish function exists only inside fish. `~/.local/bin` is the XDG Base Directory place for a user's executables. A sh launcher rather than a `#!/usr/bin/env -S python3 -I` line on apd.py, because `env -S` is not portable and the launcher keeps apd.py importable.
Supersedes: the `apd.fish` function (2026-12-08T10:55Z).

## 2026-12-18T10:30Z — apd list: the configured apps, offline (apd 0.8.0)
What: `apd list [app ...]` (aliases `l`, `ls`) prints the configured apps with kind (release or patch), source repo, installed build (versionName and versionCode read over adb; `-` not installed, `?` no device) and, for release apps, the number of verified cached tags. It uses no network and asks nothing. stdout carries the app names; an app whose config does not load is shown as a `?` row and the exit code is 2 (otherwise 0). `check` is unchanged.
Why: The user asked (2026-12-18) whether `check` or `list` is the better verb. `check` stays: `dnf check-update` is the precedent for a report-only verb with exit 100. `list` names a different job that apd lacked, the inventory without asking GitHub (`apt list`, `pkg list-installed`, `pip list`, `brew list`), so it became its own verb instead of a rename. Offline by design, like the completions, for the tablet's intermittent link.
Supersedes: nothing.

## 2026-12-18T10:32Z — patches merged into main; reopen after install carried into apd (apd 0.9.0)
What: The `patches` branch (apd 0.6.0 to 0.8.0) is merged into `main`. `main` had gained apkdelta 0.3.0 (reopen the app after installing it, 2026-12-13T08:10Z) and a root CLAUDE.md in the old single-command layout; both are carried over. `--open` and `--no-open` are options of `upgrade` and `install` (a patches app and a local patch file included), with the same rule as 0.3.0: reopen only an app that was running, unless `--open`. The version is apd 0.9.0. CLAUDE.md's REVIEW line about the verbs and the `apd` name is removed: `decisions.md` (2026-12-08T10:55Z) and `design.md` now record them.
Why: The user asked for the merge (2026-12-18) after asking why the branch was still open. It had been held back only until tablet tests, and its unverified items stay listed in `status.md`. `main`'s change was written against the removed `apkdelta <app>` command, so it could not merge as it stood.
Supersedes: nothing; 2026-12-13T08:10Z (the 0.3.0 entry) keeps its meaning with `apd upgrade` and `apd install` in place of `apkdelta <app>`.

## 2026-12-19T12:30Z — prepare SoftFog apps before installing (apd 0.10.0)
What: Before `adb install`, apd sends SoftFog Core's `PREPARE_UPDATE` broadcast to the app (explicit component `app.softfog.core.update.PrepareUpdateReceiver`). "ready" goes on; "busy: <reason>" stops the install with the reason and keeps the APK; no answer (not a SoftFog app, or an older core) installs as before. If the install then fails, apd sends `UPDATE_ABANDONED` so the app resumes what it paused. Applies to every install path (`upgrade`, `install`, patch files). 5 new tests with the fake adb.
Why: User request (2026-12-19, tbdm thread, approved): updates should be seamless; an apd install used to stop tbdm mid-download without its busy hook, so the run stayed stopped. With the hook, tbdm pauses it for the update and the new version resumes it at the same byte. Improving the shared tool rather than tbdm alone gives every SoftFog app the same behaviour.
Supersedes: nothing.

## 2026-12-21T08:10Z — dates carry a UTC mark; the version line shows a UTC date
What: Bare dates in the topic files, code comments and `REVISION_DATE` now read `YYYY-MM-DD UTC` (timestamps keep `Z`). `apd --version` prints `apd 0.10.0 (2026-12-19 UTC)`; the revision date was 2026-12-18 and is corrected to 2026-12-19, the UTC date of the 0.10.0 entry. This log is append-only and keeps its older bare dates as written; read them as UTC.
Why: User question (2026-12-21T07:53Z): a date without a time zone can be off by a day against the user's Chicago clock (evenings there are already the next UTC day). The global rule already requires a UTC mark; the bare dates broke it.
Supersedes: nothing.

## 2026-12-22T09:58Z — InExact added
What: `apps/inexact.toml` follows koedx/inexact dev builds, `private = true`. Range deltas save little there for now: `classes.dex` is stored uncompressed and is 9.4 of 11.3 MB, so any code change fetches about 82% (measured between runs 24 and 25, which differ only in build constants).
Why: User request (2026-12-22): delta updates for their own projects with builds over 10 MB.
Supersedes: nothing.

## 2026-12-23T10:34Z — Release patches: bsdiff over the whole APK, on the release itself (apd 0.11.0)
What: A release can carry patches from older builds (`<stem>.from-<sha16>.apkpatch`, format 2: whole-file bsdiff, xz streams with a 4 MiB dictionary, new module bspatch.py). apd matches them by the installed base.apk's SHA-256 and uses the cheapest of patch, range delta and full download; a patch that fails is recorded and the run falls back. The installed APK is read directly where possible, else copied over adb. CI makes them with a reusable workflow (release-patches.yml) run as a job after the app's release is published, by default from the 3 next older releases, and on demand between any two. Patches of the user's own apps live in each app's own repo; the maker and applier live only here. Filen is first; the other apps follow with 5 source builds.
Why: Range deltas save little when a dex or a large native library changes (Filen run 8 → run 9: 97% still fetched; the patch is 15.2 of 150.9 MB). The staged-patch type did not fit: it matches by versionCode, needs an anchor and a separate repo, and has no full-download path. A hash in the asset name needs no index file, no extra request and no record of what is installed. Whole-file bsdiff needs no recompression step because these APKs store their large entries. The user approved the format and the workflow on 2026-12-23.
Supersedes: the proposal of 2026-12-22 in status.md (one patch per kept dev build, made by each app's own CI).

## 2026-12-23T11:32Z — Firefox's staged patches live in koedx/apkdelta; no apkdelta-patches repo
What: `.github/workflows/fenix-nightly.yml` runs here (the reusable workflow and its caller template are merged into it) and publishes the encrypted patches as releases of koedx/apkdelta. The repo variables `FENIX_NIGHTLY_ANCHOR` and `PATCH_AGE_RECIPIENT` move here too; without them the job is skipped, so the daily schedule does not fail.
Why: The user decided it on 2026-12-23. One repo fewer to set up; this repo is public (free runners) and has no releases of its own to mix them with; the patches stay encrypted. Accepted cost: a daily job with write access in the tool's repo.
Supersedes: the separate repo in 2026-12-08T06:20Z "Binary patches for apps that ranges cannot help".

## 2026-12-23T11:32Z — A range delta is planned only without a usable patch (apd 0.11.1)
What: When the release has a patch for the installed build, apd compares it with a full download only and skips planning the range delta (3 requests, 0.2 MB and some adb reads for Filen). A range delta is planned when no patch fits, when the patch is not worth it, or after a patch has failed in the same run.
Why: User question (2026-12-23). A patch fetched less in both measured cases, the re-signed build that suits range deltas best included, so the comparison only cost time and bandwidth.
Supersedes: "the cheapest of patch, range delta and full download" in the entry on release patches of the same day.

## 2026-12-23T12:14Z — Post-quantum age keys are accepted; the workflow pins its age
What: Patch recipients may be `age1pq1...` keys as well as X25519 `age1...` keys. fenix-nightly.yml installs age v1.3.2 from its GitHub release, checked against a pinned SHA-256, instead of Ubuntu's package.
Why: `age-keygen` on the tablet made a post-quantum key, which the format check refused and Ubuntu's age 1.2.1 could not have encrypted to. Accepting it avoids making a new key and works with what current age creates.
Supersedes: age from apt in the workflow.

## 2026-12-24T05:55Z — Release patches in amvc, tbdm and InExact
What: Each app's build workflow has a `patches` job after its publish step, calling release-patches.yml with `count` 4 (amvc, armeabi-v7a APK only), 9 (tbdm) and 4 (InExact): every older dev build the app keeps.
Why: The user approved the drafted changes (lgtm, 2026-12-24). Patches are 0.03 to 1.0 MB where range deltas are 3 to 5 MB; making them takes about a minute per build.
Supersedes: the count of 5 in the entry on release patches of 2026-12-23.

## 2026-12-24T07:51Z — Adb preflight: name the cause, guide and wait
What: apd 0.12.0. `upgrade`, `install` and `anchor` make sure of an adb device before any network use. Without one they name the cause (USB debugging off, rebooted, unauthorized, offline). When USB debugging is off they offer, with one `[y/N]`, to open Developer options, wait up to 2 minutes and continue the same run; otherwise they stop with exit code 2. `check`, `list` and `--no-install` only name the cause. adb connect's own answer is shown. An explicit serial that is not online is an error at once.
Why: `apd upgrade tbdm` with USB debugging switched off still queried GitHub and ended with "nothing to do" and exit 0, although one switch brings adb back (port 5555 stays set). The user approved "guide and wait" (2026-12-24).
Not done: turning USB debugging on by itself. It needs WRITE_SECURE_SETTINGS for Termux, a lasting permission for every Termux process, and would undo a switch the user may have turned off on purpose.
Supersedes: `install` without a device downloading the full APK and failing at the install step; several devices online being a warning for `upgrade` and `install`.

## 2026-12-24T08:12Z — Adb preflight: guidance before the question, back to Termux
What: apd 0.12.1. The guidance (what opens, what to switch, how long apd waits) is printed before the `[y/N]`. Developer options is asked to open at the USB debugging switch. Once adb is back, apd brings Termux to the front with `adb shell am start`.
Why: On the tablet the settings screen covered the guidance before it could be read (test 17). Returning by itself leaves the user only the switch to flip. Approved by the user (lgtm, 2026-12-24).
Supersedes: guidance printed after the question.

## 2026-12-24T10:06Z — Developer options closes itself; no scroll hint
What: apd 0.12.2. Developer options is opened with `--activity-no-history`, so Android closes that screen, and only that one, when Termux comes back. The scroll hint is gone; the guidance names the "Debugging" section.
Why: On the tablet (test 18) the screen stayed behind and the hint did nothing: Settings reads it only from a nested bundle, which `am` can't build. Approved by the user (lgtm, 2026-12-24). Closing Settings by force-stop would also close screens the user had open.
Trade-off: leaving the screen before flipping the switch closes it too.
Supersedes: opening at the USB debugging switch (0.12.1).

## 2026-12-28T11:30Z — Shared sample patches; SoftFog Core applies release patches too
What: `tests/samples/` holds nine small release patches (two that must apply, seven that must be refused) with what must come of each. apd's tests run them, and so do SoftFog Core's (koedx/softfog, core 0.10.0), whose in-app updater now uses the same patch files; softfog's CI compares its copy with this folder. The unit tests also run in this repository's CI (`tests.yml`). A change to how apd downloads or rebuilds an APK says what Core does about it. apd itself is unchanged.
Why: In-app updates of amvc still fetched the whole APK, while apd fetched 0.45 MB. The user sees apd as Core's counterpart on the command line and wants work on one to reach the other; approved ("lgtm", 2026-12-28).
Supersedes: nothing.

## 2026-12-28T22:48Z — An app is reopened with am start, not monkey
What: apd 0.12.3. After an install, apd lists the app's launcher activities with `cmd package query-activities --components <pkg>` and opens the first with `am start`, using the launcher's action and category. No launcher activity, or an error from `am`, is a warning; before, a failure went unnoticed.
Why: The user found auto-rotate switched on after updates (2026-12-28). On Android 10 `monkey` always ends with a rotation event that unfreezes the rotation, which stores auto-rotate as on (android10-release, `Monkey.java`, checked 2026-12-28 UTC). `resolve-activity` was not used: for an app with several launcher activities it can answer with Android's chooser.
Not done: writing the setting back afterwards. It would hide the cause and change a setting that is not apd's.
SoftFog Core: nothing to do; this is not about downloading or rebuilding.
Supersedes: `monkey` in the entry on reopening after install.

## 2026-12-30T08:33Z — Staged patches from every recent build; the anchor is a hint (apd 0.13.0)
What: CI stages direct patches to the newest Firefox Nightly from every known target of the last 14 days and from the build apd last reported. apd takes the one from the installed build. Without one it offers to ask CI, by reporting the installed build and starting the workflow. A report that fails after an install is a warning. CI finds a build by its versionCode, so no archive URL is needed.
Why: The user asked (2026-12-30) what happens when an update is installed but not recorded: CI then kept patching from a build that was gone, and only a hand-typed URL repaired it. apd can always read what is installed, so no request and acknowledgement log is needed; only CI has to cover the likely builds.
Not done: chains or a tree of patches. Four daily patches cost 86.2 MB, the direct one 24.4 MB (status.md, "Patch size against age of the base"). Waiting in `apd upgrade` for the patch it asked for.
Also: a delta or patch must save at least 1 MB, for every app, instead of fetching at most 90%: what counts on a slow link is bytes, not a share (the user, 2026-12-30). Approved with "lgtm", 2026-12-30.
SoftFog Core: its updater keeps its own 90% limit for now; for apps of 5 to 10 MB the two rules rarely differ. Staged patches don't concern it.
Supersedes: one patch from the anchor (2026-12-08T06:20Z, 2026-12-23T11:32Z); the 90% limit of the worth-it gate.

## 2026-12-30T09:57Z — Staged patches read the installed APK directly (apd 0.13.1)
What: A staged patch opens the installed base.apk itself where it can, as release patches do since 0.11.0; over adb stays the fallback. The stored rebuild speed is forgotten once (`rates.json` format 3), because it was measured the slow way.
Why: The user asked why a Firefox rebuild takes 21 minutes (2026-12-30). Nearly all of it was the start of 8,093 adb calls (status.md). Approved with "lgtm", 2026-12-30.
Supersedes: reading the seed over adb only (2026-12-08T06:20Z).

## 2026-12-30T10:05Z — No range delta any more: patch or full download (apd 0.14.0)
What: apd no longer compares the installed APK with the release and fetches the changed entries. An update is the release's patch, or the full APK. Gone: planning, coalescing, assembly from two sources, and the adb read speed, adb call and round-trip rates. Kept: resuming with Range, the certificate read by range before a first install, reading the installed APK for patches, the memory of a failed patch. A partial file of an older apd is still resumed.
Why: The user asked whether it earns its complexity (2026-12-30). Over the 17 updates between all kept builds of amvc, tbdm and InExact it saved nothing worth having in 14, and in the other three the patch was a sixth of its size or less; every newer build had patches (status.md). Approved with "lgtm", 2026-12-30.
Price: an installed build without a fitting patch means a full download, and an app whose releases carry no patches always downloads in full. None is configured.
SoftFog Core: drops its counterpart too (core 0.11.0).
Supersedes: the range-delta engine (the project's first design, 2026-11-29) and its cost model (0.4.0); "A range delta is planned only without a usable patch" (2026-12-23T11:32Z).

## 2026-12-30T10:13Z — Network failures by kind (apd 0.15.0)
What: design.md, "Network failures". Offline waits without using up tries; the server's trouble is retried with doubling waits and a limit that new bytes reset; a permanent answer stops at once. The release list, never retried before, follows the same rules, as do single entries of a Firefox patch.
Why: Every failure was treated alike: four quick retries, also for a 404 and while the tablet was offline, and none for the release list. The user's rule for network code (dotfiles, scripting rules) asks for the difference. Proposed 2026-12-24, approved with "lgtm" on 2026-12-30.
SoftFog Core: unchanged. Its updater retries 5 times with growing waits; telling offline apart there is a change of its own (Android reports the network to apps directly).
Supersedes: 5 tries for every range request.
