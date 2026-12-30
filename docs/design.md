# Design

## Pieces
One command, `apd` (APK delta), with verbs; Python 3.11+ standard library only. The project and repo keep the name apkdelta.
- `apd.py`: the command line: verbs, the per-app survey, batches and prompts. Logs go to stderr; stdout carries the path of each verified APK (`list`: the app names; `check`: the names of apps with an update). `APP_VERSION` and `REVISION_DATE` are shown in the first line of every run.
- `apkdelta.py`: range-delta engine and everything the verbs share (config, releases, adb, rates and the worth-it gate, cache, transfer, install). `apkpatch.py`: patch engine (release patches: pick, apply; staged patches: load, prepare, execute, anchor). `bspatch.py`: the release-patch file format, written by CI and applied by apd (one home, so the two cannot drift). None has a command line of its own.
- `bin/apd`: POSIX sh launcher, linked as `~/.local/bin/apd` (the XDG place for a user's executables; dotfiles puts it on PATH). Finds the clone through the link (`APKDELTA_HOME` overrides) and runs `python3 -I apd.py`, so apd works from any shell, script or scheduled job, not only fish.
- `completions/fish/apd.fish`: tab completions, linked into `~/.config/fish/completions/` (see Completions).
- `apps/<app>.toml`: one file per app (`APKDELTA_APPS` overrides the directory).
- `patchgen/`: makes patches: `release_patches.py` for release patches, the rest for staged patches. The reusable workflows are in `.github/workflows/`.

## App config
| Key | Meaning |
|---|---|
| repo | `owner/name` of a GitHub repo |
| asset | Asset file name or glob; it must match at most one asset per release |
| package | Android package id |
| latest | `newest` (default): newest published, non-draft, non-prerelease. `run-number`: highest `-runN` tag suffix among non-draft releases, prereleases included |
| private | `true` for a private repo (default `false`); see Private repos |

A patches app (updated by binary patches) has only `patches` (the `owner/name` repo whose releases stage its patches; the patch series is the app name) and `package`, e.g. `apps/fenix-nightly.toml`. `check` and `upgrade` cover it, and `install FILE` applies a local patch for it; `install <app>` refuses it (first install: `adb install` the archive APK, then `apd anchor`).

"Latest" looks at the 30 most recent releases. A release whose matching asset lacks a SHA-256 digest is skipped with a warning; asking for such a tag by name is refused.

## Private repos
- Token, looked up only when the run needs the network: `APKDELTA_TOKEN`, `GH_TOKEN` or `GITHUB_TOKEN`, else `gh auth token`. None found is a preflight error (exit 2). The log names the source, never the token.
- The token goes only to the API: release metadata, and the API asset URL (`Accept: application/octet-stream`), which redirects to a short-lived signed URL. That signed URL and every byte range are fetched without the token. An expired signed URL fails a range, and the retry resolves a new one.
- Public repos never get a token, even when one is set.
- A token needs read access to the repo's contents (a fine-grained token with Contents: read on that repo is enough).

## Release conventions
Shared by apkdelta and the in-app updater of SoftFog apps (koedx/softfog `spec/02-updates.md`); each app's CI follows them.
- Dev builds: every push to `main` publishes a pre-release tagged `dev-<sha7>-run<N>` (N the workflow run number) with versioned APK names (`<app>-<version>-<sha7>[-<abi>].apk`); CI keeps the newest 5. apkdelta follows them with `latest = "run-number"`.
- Stable releases: a normal release (not a pre-release) tagged `vX.Y.Z`, the default channel of the in-app updater. The tag's workflow promotes the dev build of the same commit: it copies that pre-release's APKs unchanged into the stable release, so the stable APK is the exact file that was tested. Only if that pre-release was already pruned does it build the tag.
- The version in the tag must equal the app's APP_VERSION at that commit. The first commit after a stable tag bumps APP_VERSION; CI refuses a dev build whose version already has a stable release. So dev builds of version X always come before stable X.
- Update patches are assets of the release they lead to (see Release patches), so deleting a release deletes its patches.
- Every APK asset has GitHub's SHA-256 digest; releases without one are skipped by both tools.
- Order used by the in-app updater: version, then stable above dev builds of the same version, then run number. apkdelta's `run-number` rule sorts a `v*` release (no `-runN` suffix) below every dev build, which is right for a developer's tool that follows dev builds.

## Usage
The verb always comes first, so any app name works (an app may even be called `check` or `u`); there is no default verb. Aliases are fixed and never reassigned; docs, scripts and apd's own hints use the full verbs, and the log shows the full verb whichever was typed.
| Verb (aliases) | Does |
|---|---|
| `apd list [app ...]` (`l`, `ls`) | The configured apps: kind (release or patch), source repo, installed build (versionName and versionCode over adb; `-` not installed, `?` no device), cached tags (release apps: verified ones). Uses no network and asks nothing; stdout: the app names. A config that does not load is shown as a `?` row and the exit code is 2 |
| `apd check [app ...]` (`c`) | Installed vs target, full vs fetch size, saving, method (see Check). No prompts. Exit 100 if any app has an update |
| `apd upgrade [app ...]` (`u`, `up`) | Apps (default: all configured) whose check says update. With no names, a numbered menu is the batch's one confirmation; with names, one `[y/N]`. Not-installed apps are left to `install` |
| `apd install <app> [tag]` (`i`) | The given release (works offline when cached; reinstalls an installed tag), a first install, or the latest. Release apps only |
| `apd install FILE` (`i`) | A local `.apkpatch` or `.apkpatch.age` (any argument with a `/` or that suffix, as in `apt install ./x.deb`): rebuild and install, then report the install to CI when the patch's series is a configured patches app (`--no-anchor` skips; `--seed-apk` reads the seed from local APKs) |
| `apd anchor <app> [url]` (`a`) | Patches app: report the installed build to CI and start its workflow (see Patches) |

Verb names follow package managers: `upgrade` installs newer versions (`pkg`, `apt`, `dnf`, `brew` use `update` for refreshing an index, which apd does not have), and a local file goes through `install`.

Options: `check`, `upgrade` and `install` take `--full|--delta`; `upgrade` and `install` take `--dry-run`, `--no-install` and `--open|--no-open`; `install` with a file takes `--no-anchor` and `--seed-apk`. Every verb takes `--serial`, `--dir`, `--apps`, `--identity`. `apd <verb> -h` lists them. Exit codes: 0 ok (also a declined prompt or nothing to do), 1 install failed, 2 preflight or usage, 3 network, 4 verification, 100 `check` found an update, 130 interrupted. A run over several apps reports the first failure's code; the other apps still go ahead.

## Completions
`completions/fish/apd.fish`, a static file in fish's documented format (one `complete -c apd` line per candidate, conditions with `-n`), linked into `~/.config/fish/completions/` and loaded on the first Tab after `apd`. It offers the verbs (aliases are accepted, not offered), app names from the config directory (`APKDELTA_APPS`, else `APKDELTA_HOME/apps`, else the `apps/` of the clone the linked file lives in), cached tags for `install <app>` (tag directories with a verified file, decoded), `.apkpatch` and `.apkpatch.age` files, and each verb's options. It never runs apd or touches the network. `tests/test_completions.py` fails if its verbs, alias mapping or per-verb options differ from apd's argument parser, and (with fish 4.x) runs real completions.

## Cache
`~/dev/apkdelta/apks/<app>/<tag>/<asset>` with a `<asset>.sha256` sidecar (`sha256 size`), and `rates.json` (Worth-it gate) at the root; `--dir` or `APKDELTA_APKS` overrides the root. This is the one place for every app's APKs: they are a re-downloadable cache plus apkdelta's own state, so they stay with the tool, not in project folders. Characters unsafe in a directory name are percent-encoded. A verified cached tag installs with no network.

## Flow (upgrade and install)
1. Device: serial from `--serial`, else `ANDROID_SERIAL`, else `localhost:5555`, `127.0.0.1:5555` or `emulator-5554`, else the only online device (the three loopback names count as one device). With none online, `adb connect localhost:5555` is tried once and its answer shown. Still none: see Adb preflight.
2. Per app, the same survey as `check`: release (a given tag from the cache first; otherwise REST metadata, then cache), installed build, status. `upgrade` plans only apps whose status is update.
3. Plan per app: free space (bytes still to write + 64 MB), delta or full (cost model, see Worth-it gate), bytes to fetch, fallback cost, target path; for a patches app the staged patch and its verdict. On a first install, or when the installed state is unknown, the signing certificate is shown; if it cannot be read, nothing is installed. A failing app becomes an error in the summary and the others go on.
4. A summary, then the numbered batch, then one confirmation covering every download, rebuild, install and anchor move chosen: with no app names, a menu (Enter = all, `1 3` or `2-4` = those, `^2` = all but 2, `n` = none; an unreadable answer is asked again, up to three times, then none); with names, one `[y/N]` (with one app the question names it). `--dry-run` stops before it and writes nothing. The menu stands in for the user's one-`[y/N]`-per-batch rule: choosing apps is the explicit yes (approved 2026-12-18 UTC).
5. Each job: transfer, verify, `adb install -r` (streamed) with a live elapsed counter (a terminal redraws one line every second; otherwise a plain line every 10 s; adb's own output is shown after it ends, with the total time), show path, versionName, primaryCpuAbi, lastUpdateTime. A failed job does not stop the rest.
6. Before installing, apd asks the app to get ready: `am broadcast -n <pkg>/app.softfog.core.update.PrepareUpdateReceiver -a app.softfog.core.PREPARE_UPDATE` (SoftFog Core D-015; only the shell user may send it). A SoftFog app runs its busy hook (tbdm pauses a running download, which the new version resumes) and answers `data="ready"`; `data="busy: <reason>"` stops the install with that reason and keeps the APK. An app without SoftFog Core doesn't answer and installs as before. After a failed install apd sends `app.softfog.core.UPDATE_ABANDONED` to an app that said ready, so it resumes its work.
7. Android stops an app while it replaces it and never reopens it. If the app was running before the install (`pidof`), apd opens it again afterwards: `cmd package query-activities --components <pkg>` lists its launcher activities and `am start` opens the first. Not `monkey`: on Android 10 it always ends by turning auto-rotate on. `--open` always opens it, `--no-open` never does. A patches app is installed the same way.
7. One more `[y/N]` offers what the batch left behind: cached files in older tag directories (by file time) of each installed release app, and the built APK and patch files of each patches app. Nothing is deleted otherwise.

## Adb preflight
`upgrade`, `install` (unless `--no-install`), `install FILE` (unless `--no-install` with `--seed-apk`) and `anchor` can't work without a device, so they settle it first, before any network use. If the device can't be had, they stop with exit code 2 and nothing downloaded or changed. `check`, `list` and `install --no-install` ask nothing: they name the cause in a warning and go on without the device. An app name without a usable config is reported before adb is asked about.

The cause comes from `adb devices` and two Android properties that Termux can read, `service.adb.tcp.port` and `init.svc.adbd`:
| Cause | Seen as | apd does |
|---|---|---|
| USB debugging off | port 5555 set, adbd not running (or running without answering: then "off and on") | Says what comes next, asks one `[y/N]`, opens Developer options (Termux's `am`, else `/system/bin/am`) with `--activity-no-history`, so that the screen closes when the user leaves it, waits, brings Termux back to the front through adb, continues the same run. Declined or no answer (EOF): stops |
| Rebooted | port property empty | Says that a second device must run `adb tcpip 5555` over USB; stops |
| Unauthorized | device state `unauthorized` | Says to accept "Allow USB debugging?" on the screen, waits, continues. Does not reconnect meanwhile, so the question stays up |
| Offline | device state `offline` | Disconnects and reconnects once (every verb); if it stays offline, says to turn USB debugging off and on; stops |
| Other | another port, no Android properties, no adb | Shows adb's own answer; stops |

All guidance is printed before the question, because the settings screen covers whatever comes after it. Outside Termux nothing is brought to the front and the guidance says to come back. The screen can't be opened at the switch itself: Settings (Android 10 and 14 source) reads its scroll hint only from a nested bundle, which `am` can't build, so the guidance names the section.

The wait lasts up to 2 minutes with a visible countdown, looks every 2 s and ends with the cause as it is then. apd never changes the USB debugging setting itself. A device lost after the download fails that install with its cause and keeps the APK (exit code 1).

## Check
`apd check [app ...]` (default: every app in the config directory) asks nothing, downloads nothing beyond planning requests and writes nothing but `rates.json`.
- Per release app: installed versionName and versionCode (`dumpsys package`), base.apk size, the latest release by the app's rule, and a status. The installed build is identified among the 30 recent releases: only when a release asset has the installed base.apk's size is the file hashed, on the device with `sha256sum` (toybox) or, if that fails, streamed over adb and hashed here. Same SHA-256 as the latest asset: up to date. Same as an older release: update, with how many releases behind. No match: update (the installed build is not one of the recent releases). Not installed, or no adb device: reported, not an update.
- For an update it plans the transfer exactly as an install would (same delta-or-full decision, Worth-it gate, recorded delta failures, resumable partial, `--full`/`--delta`) and prints the bytes to fetch and the bandwidth line; a verified cached APK of the latest tag needs no download.
- Per patches app: installed versionCode, the staged releases of its series, and a status: a patch from the installed versionCode is an update (patch size, bandwidth line, apkpatch's verdict); the newest staged target equal to the installed versionCode is up to date; anything else is unknown, and `apd upgrade` asks CI for a patch.
- Each app ends with a `run :` line (`apd upgrade <app>`, or `apd install <app>` when not installed). The summary is a table, one line per app: status, installed (versionName and, when identified, its release tag or versionCode), target, full size, bytes to fetch, saving, and how (delta, full, cached, patch), or a note (error, not installed, no patch from the installed build).
- stdout carries only the names of apps with an update, one per line. Exit: if any app's check failed, the first failure's code (it wins, so a script never mistakes a partial check for a clean one); else 100 if any app has an update; else 0. The other apps are still checked and reported after a failure.

## Delta
- Seed: the installed base.apk, read with `adb exec-out "dd if=FILE bs=65536 skip=K count=C 2>/dev/null"` over the 64 KiB blocks around the wanted bytes; the extra leading and trailing bytes are dropped. `skip=` seeks, so a read costs the same anywhere in the file (toybox `tail -c +N` reads through the first N bytes: 0.15 s at the start, 1.06 s at 150 MB on the tablet). Whole blocks because the tablet's toybox 0.8.0 dd has no `iflag=skip_bytes`.
- An entry's byte region is reused when name, CRC, sizes, method, flags and region length all match. Regions contiguous in both files are coalesced; copy runs under 64 KiB are fetched. Everything else (changed entries, signing block, central directory) is fetched, one Range request per gap. Multi-range is never used (the release CDN returns 501).
- Redirects are resolved once, re-resolved on error; 5 tries per range; each response must be 206 with a matching Content-Range.
- zip64, or a seed that cannot be read or parsed while planning, means a full download. A network error while planning stops the run.

## Worth-it gate (apkdelta 0.4.0, apkpatch 0.3.0)
A delta is used only when it costs less than one full download; otherwise the plan says `mode : full download (delta not worth it: ...; --delta forces it)`. `--delta` forces the delta (the plan still shows the verdict).
- Cost model, in seconds: each range request costs its round trip plus 2x its download time; each seed copy costs one adb call plus its read time. Download time counts double (`LINK_WEIGHT`) because the link is shared: a byte not downloaded also frees the link for other users, while round trips, adb reads and CPU load only this device. A full download is one request plus 2x its download time.
- Coalescing (after the 64 KiB rule): a seed copy becomes a fetch when that is cheaper, which merges the fetches on both sides into one request. Copies are converted one at a time until none gains. If none are left, the plan is a full download.
- Gates: the delta must save at least 1 MB (`MIN_SAVED`) of the bytes still needed, and its time saved must exceed its overhead. A resumed partial is judged on what is left.
- Rates: round trip, download speed, adb read speed, adb call time, and apkpatch's rebuild speed. This run's round trip and adb call time come from the planning requests; the rest (release-patch rebuild speed `patch_Bps` included) from `<cache root>/rates.json`, a moving average (new sample weight 0.25) updated after every run with bodies of 256 KiB or more and seed streams of 1 MiB or more. Until measured, slow-link defaults (1 s, 200 kB/s, 20 MB/s, 0.15 s, 5 MB/s) apply, so an unknown link leans to delta. `APKDELTA_RATES="bw_Bps=150000,rtt_s=1.5"` pins values; pinned keys are not learned. The file carries `format: 2`; an older file's adb call time (measured with tail) is dropped on load.
- The plan prints a `link :` line (each rate and its source: pinned, this run, measured, default), a `coalesce :` line when copies were fetched instead, and a `verdict :` line.
- Patches apps: before downloading, the patch is compared with the full APK: 2x the download time saved against the rebuild time (target size / rebuild speed), plus the same minimum of 1 MB. There is no full-download path for them, so a negative verdict warns and marks the app in the batch (declining the batch leaves the update to a manual install). The rebuild speed is learned from each rebuild, the download speed from each patch download.

## Partial files and resume
- `<asset>.part` is always a prefix of the target APK, whichever source its bytes came from, so a delta or a full download can continue it.
- `<asset>.part.json` records the target's sha256 and size and whether any byte came from the seed. A partial without a matching record, or larger than the target, is overwritten.
- Interruption or network failure keeps the partial; a rerun resumes it.
- Seed read failure mid-assembly: bytes of the failing segment are dropped and the rest is downloaded in full.
- Failed verification removes the partial. If the file used seed bytes or resumed an earlier partial, one full download from byte 0 follows in the same run; a failure then removes it too (exit 4).

## Delta failure memory
A seed read failure mid-assembly, a failed verification of a file containing seed bytes, or a release patch that cannot be applied writes `<app>/state.json`; later runs for that app download in full. `--delta` tries delta again, and success removes the record. Network interruptions and planning problems are not recorded.

## Bandwidth line
Every plan and every finished transfer prints `bandwidth : <used> of a <full> full download: saves <saved> (<pct>%)`, green when something is saved. apkdelta counts the range bytes (the final line includes planning requests); apkpatch counts the patch file plus any entries fetched by range.

## Release patches (bspatch, apd 0.11.0)
A release may carry patches from older builds of the same app: `<asset stem>.from-<first 16 hex digits of the source SHA-256>.apkpatch`, e.g. `Filen-armv7.from-6398cfdf9f12c260.apkpatch`. They suit apps whose large entries are stored uncompressed (the Android Gradle Plugin's default for native libraries, and for dex from minSdk 28); a changed deflated entry would patch badly, which the minimum saving catches.
- Format 2, mode `file`: a tar of `manifest.json.xz` (format, mode; source and target SHA-256, size, tag, name) and `ctrl.xz`, `diff.xz`, `extra.xz`, the three streams of one bsdiff over the whole APK, xz with a 4 MiB dictionary.
- Choice: the installed base.apk's SHA-256 is matched against the names in the release metadata, so it costs no extra request. The patch is used when it saves at least 1 MB of the bytes still needed and costs less (cost model above, plus the rebuild) than a full download. A range delta is planned (about 3 requests, 0.2 MB for Filen) only when no patch is used, or after one has failed: a patch fetches less even in a range delta's best case (status.md "Release patches, measured"). `--full` ignores patches; `--delta` takes one even when a full download is cheaper, and after a recorded failure.
- Apply: the patch is downloaded resumably and checked against its digest; the installed base.apk is opened directly when this process can read it (Termux can on the tablet), else copied over adb first; plain Python rebuilds the APK in about 50 MB of RAM and compares it with the release's SHA-256. The patch file is deleted once the APK is verified.
- Failure: a patch that does not apply, or an unreadable source, is recorded (Delta failure memory) and the same run plans and takes a range delta or full download. A network failure stops the run and keeps the partial patch.
- Space: patch + new APK + 64 MB, plus the old APK when it has to be copied. Too little means the patch is not used.
- Making them: the app's repo calls the reusable workflow `.github/workflows/release-patches.yml` (inputs `asset`, `from`, `to`, `count`) in its own job after the release is published, and on demand. `patchgen/release_patches.py` patches from the `count` (default 3) next older releases, or from the tags in `from`; it skips releases without a digest, with the same APK, or signed with another certificate, applies each patch with bspatch.py before uploading it, and leaves existing patches alone, unless the target APK was uploaded again after them (a re-run build). GitHub starts no `release` workflow for a release made with `GITHUB_TOKEN`, so the call has to be a job.
- The other reader: SoftFog Core's in-app updater (koedx/softfog, `ApkPatch.kt`, from core 0.10.0) picks and applies the same patch files. Both run `tests/samples/` (made by `tests/make_samples.py`) in their tests, and softfog's CI fails while its copy differs. So a new format or a new kind of step gets a sample here first; installed apps with an older Core refuse a format they don't know and fetch the changed files instead, so a format change costs them the saving until they update once.
- First user: koedx/filen-apk-armv7 (works on the tablet, 2026-12-23). amvc (4), tbdm (9) and InExact (4) patch from every older dev build they keep.

## Signing certificate
Read from the APK Signing Block (v2, v3, v3.1), else from the v1 META-INF signature file, fetched by range before any download. It is what the APK declares: apkdelta does not verify the signature (Android does at install). After a first-install download the certificate is read again from the verified file and must match the one shown.

## Patches (apkpatch)
Staged patches, for third-party apps (the user's own apps use Release patches). For apps whose changed entries are large compressed files (Firefox Nightly: `libxul.so` etc.), range deltas save little (83-99% still fetched), so a CI job publishes a binary patch instead.
- Byte parity: a target APK is rebuilt from the raw content of every entry plus its zip metadata (headers, alignment, signing block, central directory, kept verbatim in the patch). Deflated entries are recompressed with stock zlib at the level recorded per entry (AGP packaging: 6 for `.so`/`.dex`, 9 for small files). zlib-ng and Chromium's zlib produce different bytes: both tools refuse a non-stock zlib (self-test vector), and each rebuilt entry is checked by SHA-256, size and CRC-32 of its compressed bytes.
- Patch file (`.apkpatch`, tar; published as `.apkpatch.age`, see Encryption): `manifest.json.xz` (target URL, size, SHA-256, certificate, per-entry plan), `meta.zst`, one zstd `--patch-from` delta per changed entry of 1 MiB or more, one delta over all smaller changed entries, and new entries with no seed compressed alone.
- Seed: the installed app's APKs (all splits), opened directly when this process can read them (Termux can on the tablet), else read over adb, two calls per entry; an AAB stands in for an app installed from Google Play, whose splits Play generated from it. A seed entry whose SHA-256 differs is replaced by a Range fetch of that target entry from the target URL.
- Which builds: every patch goes straight to the newest build (chains and trees of patches cost more, status.md "Patch size against age of the base"). CI patches from each build that an existing release names, as source or target, up to 14 days old, and from the reported build whatever its age. One release per patch, `<app>-<sourceVC>-to-<targetVC>`; the notes give only sizes and a `target-size:` line (for the worth-it verdict). The tags are CI's only record of earlier targets, so releases to an older target are deleted once the new patches exist, except one tag for a build whose patch failed.
- Reported build: the repo variable `<APP>_ANCHOR` (`FENIX_NIGHTLY_ANCHOR`) holds the build apd last reported as installed: versionCode, SHA-256, size and, if known, the archive URL. It is a hint: apd reads the installed build itself at every check, so a missing or outdated report costs at most a request. Without a URL, CI finds the build in the archive by its versionCode, which counts build hours (8 per hour), and compares versionCode and SHA-256.
- CI: `.github/workflows/fenix-nightly.yml` in this repo runs `patchgen/fenix_nightly.py` daily at 06:17 UTC, on dispatch, and when apd asks for a patch, with system Python, zstd and age, up to 4 patches at once. It is skipped until the repo variable `PATCH_AGE_RECIPIENT` is set. Patches that exist are not made again. A failed patch doesn't stop the others; the run then ends with an error. The patches are releases of koedx/apkdelta itself, which has no other releases; their tags share the `fenix-nightly-` prefix, and pruning deletes only those.
- Client: `apd upgrade` takes the patch from the installed versionCode. It re-enables the workflow (scheduled workflows in public repos stop after 60 days without activity; best effort, a missing gh only warns), downloads the patch resumably (release digest checked), decrypts it, rebuilds, verifies, installs, asserts the install (one APK file, versionCode, `base.apk` SHA-256 = target) and reports it (`gh variable set`); a report that fails is only a warning. Without a patch from the installed build, `apd upgrade` offers to ask for one: it reports the installed build and starts the workflow, and a later `apd upgrade` takes the patch. `apd anchor <app> [URL]` does the same by hand. `apd install FILE` takes a local `.apkpatch` or `.apkpatch.age` file.
- Encryption: this repo is public (free runners), but a patch is a derived copy of a third-party build, so it is published only age-encrypted to the public key in the repo variable `PATCH_AGE_RECIPIENT`; the workflow refuses to publish without a valid `age1...` recipient (an X25519 key, or an `age1pq1...` post-quantum one, which needs age 1.3 or newer on both sides, so the workflow installs a pinned age). The target's name, URL and SHA-256 stay inside the encrypted manifest. apkpatch checks the release digest of the `.age` file, then decrypts it next to the download with `~/.config/apkdelta/age-key.txt` (`--identity`, `$APKPATCH_AGE_KEY`), made once with `age-keygen`. The `.age` file is kept for reruns; the cleanup prompt after install deletes both files.
- Disk and memory: the plan states the space needed (target + largest delta pair + small/new blobs + 64 MB margin); zstd needs about 240 MB RAM for `libxul.so`.

## Not in v1
Split APKs and zip64 for range deltas (apkpatch reads split APKs as a seed), GitHub Actions artifacts.
