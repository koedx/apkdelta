# Status — 2026-12-30T09:57Z

## UNVERIFIED claims
- apd 0.12.2 on the tablet (test 10; local tests only): the Developer options screen closing itself once Termux is back in front.
- Adb preflight cases not yet met on the tablet: declined, rebooted (port property empty), unauthorized, offline.
- apd 0.11.1 on the tablet: planning without the range delta when a patch fits, and planning one after a patch has failed (local tests only). Peak memory of a rebuild there (47 MB in the workspace).
- Firefox patches on the tablet: download, decrypting with a post-quantum key, rebuild and install of the staged patch.
- Range-delta seed reads could open base.apk directly too, saving the adb calls. Not done.
- apd 0.13.1 on the tablet: a Firefox rebuild with base.apk read directly takes a few minutes at most (an estimate). Before, each unchanged or small entry took two adb calls, 8,093 for 2016200560 → 2016204880 (counted 2026-12-30 UTC): at 0.11 to 0.16 s a call, 15 to 22 min, the whole measured rebuild time. From a local file the same rebuild takes 12 s in the workspace.
- A SoftFog app resuming a paused download after an apd install (its "ready" answer was seen from tbdm 0.7.34, test 17, with no download running).
- apd 0.7.0 on the tablet (local tests only): the `upgrade` menu and the `check` table in a narrow tmux pane (long tags widen it).
- apd 0.6.1's progress line on the tablet (local pty test only): a redraw each second, ETA counting down, a stall shown as falling speed.
- apd 0.6.0 on the tablet (local tests only): the verbs and batch prompts; the fenix-nightly check and update against the staged patches (now releases of koedx/apkdelta; nothing staged yet); `apd install FILE` moving the anchor for the local 161 to 164 patch assumes its manifest names the series `fenix-nightly`.
- apkdelta 0.4.1's dd seed reader on the tablet (local tests only); throughput of large dd copies over adb.
- age on the tablet (`pkg install age`) and on ubuntu-latest (`apt-get install age`); decrypt time on the tablet.
- Worth-it gate defaults: the slow-link default rates (1 s round trip, 200 kB/s, adb read 20 MB/s, adb call 0.3 s, rebuild 5 MB/s) are guesses until rates.json has tablet measurements; time to first byte as the per-request cost (TCP/TLS setup through the proxy included) is assumed, not measured; 2x link weight and 90% limit are judgement calls to revisit after a few tablet runs.
- The patch engine on the tablet: Termux Python's zlib passing the self-test (tablet reported `zlib 1.4`, expected stock), the adb seed read, zstd memory use (~240 MB measured in the workspace), install and the anchor assert/`gh variable set`.
- The CI path on GitHub: system Python's zlib on ubuntu-latest being stock, run time (160 s at -19 in the workspace; -22 slower), `gh release` publish and prune with `GITHUB_TOKEN`, and `vars` passing the anchor through the reusable workflow.
- `gh workflow enable` resetting the 60-day inactivity timer.
- apd 0.13.0 on the tablet: a Firefox upgrade and asking CI for a patch (test 12); and the new fenix-nightly.yml on GitHub: run time and memory with 4 patches at once.
- Where the long install wait goes (signature verification and dex optimization after the last byte) is inferred, not measured.
- On the tablet: the verification-failure fallback; later runs defaulting to full after a recorded delta failure; `--delta` retrying and clearing the record.
- Delta savings for publishers other than koedx/filen-apk-armv7.
- Patch-format study (below): sizes come from two Firefox Nightly pairs only; apply time and RAM on the tablet for a plain-Python bsdiff applier and for an armv7 Zucchini build are not measured.

## Verified on the tablet
| Test | Result | Time |
|---|---|---|
| 19 `apd install tbdm --open` (0.13.0, 0.7.38 → 0.7.41 by release patch, 5 releases behind): 0.9 MB for 5.5 MB, rebuilt in 0.8 s, SHA-256 OK, installed in 0:04, reopened with `am start`. `apd check`: Firefox still 2016200560, patch to 2016204880 found (38.3 MB); rebuild speed measured at an earlier Firefox rebuild 108 kB/s, so about 21 min for 137.9 MB. Auto-rotate was still off when read at 2026-12-30T09:17Z | pass | 2026-12-30T08:44Z |
| 18 `apd upgrade tbdm` with USB debugging just switched off (0.12.1): the leftover "offline" connection was reset, then the cause named; guidance readable before the question; adb came back as localhost:5555, `am start` over adb brought Termux to the front and the run went on (up to date, nothing to do). The scroll hint had no effect, which led to 0.12.2 | pass | 2026-12-24T08:23Z |
| 17 `apd upgrade tbdm` with USB debugging off (0.12.0, run 219 → run 220): cause named (port 5555 set, adbd not running, adb answered "Connection refused"), Termux's `am` opened Developer options, the wait saw emulator-5554 come back and the same run went on; release patch of 0.1 MB for 5.4 MB, rebuilt in 0.5 s, SHA-256 OK, prepare broadcast answered "ready", `adb install -r` 0:03. The guidance printed after the question was covered by the settings screen, which led to 0.12.1 | pass | 2026-12-24T07:59Z |
| 16 `apd upgrade filen --open` (0.11.0, run 8 → run 9 by release patch): free-space preflight, patch matched by the installed SHA-256 and chosen, 15.2 MB at about 0.11 MB/s, base.apk read directly, rebuilt in 21.6 s (7.0 MB/s), SHA-256 OK, `adb install -r` 0:41, versionName 4.0.21, armeabi-v7a, opened by `--open`, process alive 20 s later; cleanup prompt removed runs 6 and 8 (308.7 MB) | pass | 2026-12-23T11:14Z |
| 14 `apd upgrade amvc` (0.10.0, 2026-12-21T08:00Z, amvc dev-9113a95-run44 to dev-e9c3338-run49): free-space preflight, delta of 3.1 MB in 5 requests (9.8 MB full, 69% saved) with the dd seed reader copying 6.8 MB from the installed APK, assembly 0.19 to 0.81 MB/s, verify OK, prepare broadcast sent (exit 0), `adb install -r` Success in 0:04, versionName 0.0.11, cleanup prompt removed the old run's files; reopen skipped because the app was not running (reopen itself unverified) | pass | 2026-12-21T08:00Z |
| 13 apd 0.10.0 on `main` (tablet checkout switched from `patches`): `apd --version` prints 0.10.0; `apd check amvc filen tbdm` gives the same results as test 12, exit 100 (updates available); fish Tab completion works as reported by the user | pass | 2026-12-21T07:10Z |
| 12 apd 0.9.0 first tablet run (checkout was still on branch `patches`, db583ba to 8a770c2, so not 0.10.0): `bin/apd` linked into `~/.local/bin` runs through termux-exec (`type apd` resolves, `apd --version` prints); `apd list` shows all four apps with installed versions via adb (amvc 0.0.11, fenix-nightly 164.0a1 (2016200560), filen 4.0.19, tbdm 0.7.34); `apd check` parses `dumpsys` on Android 10, hashes with toybox `sha256sum` (no fallback line), reports amvc and filen as updates and tbdm as current with a matching sha256; amvc plan: delta, 3.0 MB of 9.8 MB (70% saved); filen plan: full download (delta 97%); fenix-nightly: GitHub 404 as expected, so the summary says 1 app failed and exit is 3 | pass | 2026-12-21T07:07Z |
| 1 dry run | pass | not recorded |
| 2 delta from the installed run 6, verify, install | pass | 2026-11-30T07:56Z |
| 3 cached install, no download | pass | 2026-12-01T09:40Z |
| 4a full download, interrupt, rerun | pass for interrupt and resume: interrupted at 8.4 MB, rerun resumed from byte 8388608, then stopped on purpose | not recorded |
| 4b resumed full download to completion | pass: a verified APK cut to a 146000000-byte partial (hand-written record, `seed: false`), `--full --no-install` fetched 8.3 MB and verify passed | 2026-12-01T10:15Z |
| 5 seed failure fallback (`--no-install`) | pass: warning, failure recorded in state.json, full download started from byte 0; stopped at 12.6 MB | 2026-12-01T09:49Z |
| 7 first install: `adb uninstall io.filen.app`, then `apkdelta filen apk-7153fce-run8` from the cache; "not installed (first install)", certificate shown (8E:D4:E4:B3...D6:81:D3) and the install succeeded | pass | 2026-12-02T09:26Z |
| 8 pruning: after that install, one `[y/N]` removed the older run 6 files and its empty directory | pass | 2026-12-02T09:26Z |
| 6 install counter (0.2.1): cached run 8 reinstalled; live ticking seen by the user; adb install took 0:24 | pass | 2026-12-02T09:44Z |
| extra: `--no-install` run of run 6 in the test 5 directory | delta pass: 0.3 MB network, verify ok. No partial or failure record was present, so resume was not exercised | 2026-12-01T10:00Z |
| 10 worth-it gate dry runs (0.4.0), filen run9 over the installed build: delta would fetch 97-98% (3.3-3.8 MB saved for 9-13 range requests), refused by the 90% limit; a pinned 50 MB/s link refused it because every seed copy was cheaper to download; rates.json stored after the first run | pass | 2026-12-08T07:54Z |
| 11 seed read timing (toybox 0.8.0-android): 64 KiB at 0 / 75 MB / 150 MB took 0.15 / 0.69 / 1.06 s with `tail -c +N`, 0.16 / 0.14 / 0.13 s with `dd skip=`; bare exec-out 0.11 s. Led to the dd reader in 0.4.1 | pass | 2026-12-08T09:01Z |
| 15 `apd upgrade inexact` (0.10.0, 2026-12-22T10:13Z, private repo, dev-7aa7252-run25 to dev-2fea6af-run26): token from `gh auth token`, delta used 9.6 MB of 11.3 MB (16% saved), verified, installed | pass | 2026-12-22T10:15Z |
| 9 private repo (koedx/tbdm, 0.2.1) | pass: token from `gh auth token`, run-number rule picked dev-ca0e3bf-run10, delta of 2.8 MB in 2 range requests through the API asset URL, digest verified, install Success, versionName 0.3.0 | 2026-12-02T10:56Z |

Test 5 detail: `adb kill-server` during the copy ended `adb exec-out` with exit status 0 after 36584960 of 154145972 bytes, so only the length check caught the failure. A later `adb devices` showed `emulator-5554` online again.

## Release patches, measured (Claude workspace, Linux x86-64, 2026-12-23 UTC)
- Filen run 8 → run 9 (154.4 → 150.9 MB): bsdiff 4.3 took 125 s and 1.3 GB; the patch is 15,185,920 B. Streams: ctrl 0.76, diff 4.74, extra 9.68 MB. xz dictionaries of 4, 8, 16 and 64 MiB differ by less than 10 kB in total, so 4 MiB is used.
- bspatch.py rebuilt run 9 byte-exact in 1.7 s with 47 MB peak memory (old file read from disk; the earlier 310 MB was stock bspatch, which loads everything).
- patchgen/release_patches.py against the real releases (upload stubbed): run 8 patched and checked in 212 s; runs 6 and 5 skipped because they are signed with the old debug certificate.
- On GitHub (koedx/filen-apk-armv7 patch run 51312194107, 2026-12-23T10:42Z): the reusable workflow made, checked and uploaded the run 8 patch in 3.5 min, byte-identical to the workspace one (sha256 cc471493…). `apd upgrade filen --no-install` against that release (real GitHub, fake adb serving run 8) picked it and rebuilt run 9.
- `apd upgrade` with the real APKs, mock GitHub and fake adb: patch chosen, applied, verified, both with direct reads and with the copy over adb.
- Patch against range delta: run 8 → run 9, 15.19 MB against 146.97 MB. Best case for a range delta (run 6 → run 8, the same build re-signed): 0.17 MB against 0.27 MB. With the tablet's rates (160 kB/s, 7 MB/s rebuild, 8.1 MB/s adb read) the estimated times are 117 s against 926 s, and 23 s against 21 s.
- Firefox, whole path (workspace, stub gh, zstd -19): installed build 2016200560 (archive 2026-12-06-21-27-59) → 2016203728 (2026-12-23-09-36-33): 53.4 MB encrypted patch of 137.7 MB, 2 min 19 s to make; `apd install FILE --seed-apk` decrypted it and rebuilt the target byte-exact. It needs 467 MB of free space.
- fenix-nightly.yml on GitHub: run 51329679522 (2026-12-23T12:14Z) staged 2016200560 → 2016203728 as a 37.7 MB encrypted patch (full 137.7 MB) in 3.5 min; the runner's zlib is stock 1.3.1.
- The user's other apps, newest dev build, maker run against the real releases with uploads stubbed (2026-12-23 UTC). Every large entry is stored, so whole-file patches fit:

| App | Full | Patch from the previous build | From the oldest kept | Range delta (previous) | Time for all |
|---|---|---|---|---|---|
| amvc run 49 | 9.80 MB | 0.03 MB | 0.48 MB | 2.98 MB | 4 patches, 25 s |
| tbdm run 219 | 5.40 MB | 0.65 MB | 0.99 MB | 5.24 MB | 9 patches, 67 s |
| InExact run 30 | 4.64 MB | 0.37 MB | 0.77 MB | 4.57 MB | 4 patches, 27 s |

- Tablet (2026-12-23T10:13Z): Termux reads /data/app/io.filen.app-…/base.apk directly (mode 0644, path from `adb shell pm path`); sha256sum of 154.4 MB took 0.88 s; 876 MB of RAM available.

## Patch-format study (Claude workspace, Linux x86-64, 2026-12-08T10:14Z)
Firefox Nightly 164.0a1 armeabi-v7a, builds 2026-12-06T21:27:59Z → 2026-12-07T09:52:26Z (12 h); libxul.so also 2026-12-04T21:59:48Z → 2026-12-07T09:52:26Z (2.5 days). Every patch below rebuilt its target byte-exactly. Sizes in MiB.

| | zstd (apkpatch today, --ultra -22) | bsdiff + xz -9e streams | Zucchini + xz -9e |
|---|---|---|---|
| libxul.so, 12 h | 15.09 | 8.82 (bz2 as stock: 10.99) | 7.70 |
| libxul.so, 2.5 days | 15.22 | 8.91 | 7.76 |
| classes*.dex (3) | 6.24 | 4.21 | 4.49 as vendored; 2.87 with DEX support |
| changed entries ≥ 1 MiB | 23.32 | 14.49 | ≈ 11.91 with DEX support |
| whole .apkpatch | 23.81 (24,965,120 B) | ≈ 14.98 | ≈ 12.40 with DEX support |

- xz -9e over the shipped zstd parts: 23.55 → 23.54 (no gain). zstd's own hint `--single-thread --zstd=targetLength=4096,chainLog=30`: libxul 15.09 → 14.49. omni.ja stays ≈ 1.0 with every tool.
- Zucchini is Mozilla's vendored copy (Chromium b6d2f6e, 2023-08-01) built with plain clang++ from 78 files. It found 0% of libxul.so until a one-line fix: lld's `.relro_padding` (SHT_NOBITS) section was given a file range, which breaks Zucchini's offset↔address map; NOBITS sections now get none. Chromium main (dac0033, 2026-12-08 UTC) has the same code. Mozilla disables DEX; adding Chromium's disassembler_dex.cc of the same revision re-enables it (79 files).
- Costs: bsdiff on libxul 85-148 s. Zucchini gen libxul 246-279 s, 1.97 GB RSS; apply 3.6 s, 323 MB RSS; DEX gen 42-68 s, ≤ 210 MB.
- Termux (arm, checked 2026-12-08 UTC): no bsdiff, bspatch, Zucchini or HDiffPatch in the main, root, x11 or TUR repos; xdelta3 3.2.2, zstd 1.6.0, xz-utils 5.8.5, python 3.14 (lzma, bz2) and python-numpy 2.5.5 are there. bsdiff4 on PyPI ships no Android or armv7 wheel. A plain-Python applier adds bytes with big-int arithmetic: 117 MiB in 0.40 s here.

## Verified in the workspace (Linux, not the tablet), 2026-12-28 UTC
- apd 0.12.3: 169 local tests pass (15 skipped), 2 of them new, on reopening.

## Verified in the workspace (Linux, not the tablet), 2026-12-30 UTC
- apd 0.13.0: 177 local tests pass (10 skipped); 0.13.1: 178, one of them that a staged patch reads base.apk without a single adb read.
- `fenix_nightly.py` against the real archive with a stand-in for gh (zstd -3 for speed): 3 builds found by versionCode and patched to 2016204984, old releases deleted, a build that doesn't exist reported and its tag kept, a rerun made only what was missing. One encrypted patch applied with `apd install FILE --seed-apk`: byte-exact.

## Verified in the workspace (Linux, not the tablet), 2026-12-24 UTC
- apd 0.12.1 and 0.12.2: 166 local tests pass (10 skipped).
- apd 0.12.0 adb preflight: 163 local tests pass (10 skipped: fish and two tools missing), 12 of them on the preflight (every cause, wait and continue, declined, timeout, no network use before it). Run with the real adb 34.0.4 client and stand-ins for `getprop` and `am`: adb's answer shown, countdown redrawn on one line, exit code 2.

## Verified in the workspace (Linux, not the tablet), 2026-12-08 UTC
- Firefox Nightly 164.0a1 (2026-12-06T21:27:59Z build) rebuilt from raw entries with stock zlib: SHA-256 identical (3866cf2f...0a0c); 4,073 entries, 0 literals, 489 KB metadata.
- apkpatch from simulated Play splits of the 161.0a1 AAB (2016193655): 62.0 MB patch, byte-exact result in 10 s; zlib-ng refused at preflight.
- CI driver against live archive.mozilla.org with a stub gh: anchor 2016200464 → newest 2016200760, 32.9 MB patch, publish then prune calls as designed.
- 39 local tests pass.
- apkpatch 0.4.0 encryption: 58 local tests pass (encrypted round trip, wrong or missing identity, refusal without a recipient, neutral notes).
- apd 0.9.0: merged `patches` into `main`; reopen after install ported from apkdelta 0.3.0 (`--open`/`--no-open` on `upgrade` and `install`, also for patches apps; 3 tests, one through the patches path); 119 local tests pass.
- apd 0.8.0: `list` (`l`, `ls`), 6 tests (offline with a closed API address, aliases and names, verified cached tags, not installed and no adb, broken config row with exit 2, unknown app and empty config) and 3 completion cases; 114 local tests pass.
- apd 0.7.1: `bin/apd` launcher, 5 tests (through a link on PATH, arguments and exit code, `-I` isolation, `APKDELTA_HOME`, executable bit); 108 local tests pass.
- apd 0.7.0 (verbs `check`/`upgrade`/`install`/`anchor` with aliases `c`/`u`,`up`/`i`/`a`, `install FILE`, `check` table, `upgrade` menu, fish completions): 103 local tests pass, 9 of them on completions (5 run fish 4.9.3).
- apd 0.6.0 (one command with verbs): 86 local tests pass, including batch update (one prompt, a failing app does not stop the others, one cleanup prompt across apps), a patches app updated end to end (mkpatch patch served by the mock GitHub, rebuilt byte-exact over the fake adb, installed, anchor call), `apd apply` plain and encrypted, and an app named `check`.
- 0.5.0 `--check`: 76 local tests pass (update, up to date with no range request, hashing fallback, unknown build, not installed, no adb, cached, recorded delta failure, error precedence, all apps by default, patches app: staged, current, anchored elsewhere, refused by `apkdelta <app>`).
- 0.4.0 / 0.3.0 worth-it gate: 53 local tests pass (cost model, coalescing, rates file, forced and refused deltas in the mock flow).

## Verified in the workspace (Linux, not the tablet), 2026-11-29 UTC
- 28 local tests pass (tests/).
- Real release assets, real CDN, fake adb serving the real run-5 APK as seed: dry-run plan identical to filen_delta (77.9 MB from the seed in 5 segments, 76.4 MB in 6 ranges). Ctrl-C at 30.5 MB, rerun resumed and fetched 70.2 MB; result matched the run-6 sha256.
- Certificate fingerprint of the real run-6 APK matched androguard.
- Both source bugs reproduced against filen_delta.py (spec 17) with a mock server: a rerun after interruption truncates the .part; a complete bad .part fails forever with --full without fetching anything.

## Known issues
- After a seed failure rolls the partial back, `.part.json` keeps `seed: true` even when no seed bytes remain (found by reading the code). If a later run's verification of that partial failed, state.json would blame seed bytes. Not fixed.

## Tablet test plan (parity with filen_delta; apd verbs since 0.6.0)
1. `apd install filen --dry-run`
2. With run 6 installed and an empty cache, `apd install filen apk-7153fce-run6`: delta from the same version, about 0.1 MB to fetch. Covers delta, progress bar, verify, install.
3. Rerun the same command with the network off: cached install.
4. Full download and resume (154 MB): `apd install filen <tag> --full --no-install` on an uncached tag, Ctrl-C partway, rerun.
5. Seed failure fallback: run `adb kill-server` during an assembly. It records a delta failure; clear it with `--delta`.
6. Worth-it gate (0.4.0): `apd install filen --dry-run` twice; the first `link :` line shows defaults, the second measured rates from `~/dev/apkdelta/apks/rates.json`. Then `APKDELTA_RATES=bw_Bps=50000000 apd install filen --dry-run` should prefer a full download, and adding `--delta` should force the delta.
7. Check (0.5.0): `apd check; echo $status` with filen current, then with an older filen installed (expect 100 and `filen` on stdout); `apd check amvc` with the device disconnected from adb (`adb disconnect`) reports unknown, exit 0. Note whether the log says "hashing over adb instead" (no toybox sha256sum).
8. Batch (0.7.0): with two apps behind, `apd upgrade --dry-run`, then `apd upgrade` and answer `2` at the menu: only the second is installed, then one cleanup prompt. `apd u filen` asks [y/N].
9. Completions (0.7.0; DONE 2026-12-21 UTC, user reports Tab works; which completions were tried is not recorded): link the file as in the README, then Tab after `apd `, `apd i `, `apd i filen ` (cached tags) and `apd up --`.
10. Adb preflight (0.12.2): turn USB debugging off, then `apd upgrade tbdm` and answer `y`: once the switch is on, Termux comes back by itself, no Developer options screen is left among the recent apps, and the run goes on. Answering `n` stops with exit code 2; `apd check tbdm` only names the cause.
11. Reopening (0.12.3): with auto-rotate off, `apd install tbdm --open`; TBxDM opens and `adb -s emulator-5554 shell settings get system accelerometer_rotation` still prints 0.
12. Patches without an anchor (0.13.0), after the workflow is on `main`: `apd check fenix-nightly`, then `apd upgrade fenix-nightly`. With a patch from the installed build it upgrades; without one it asks CI, and about 5 minutes later the same command upgrades.

## Next steps (ordered)
1. DONE: tablet clone switched to main (2026-12-01T10:25Z); test directories removed.
2. DONE: tools/delta retired in koedx/filen-apk-armv7 and its build-ci.md points at apkdelta (commit 440e591, 2026-12-01 UTC).
3. DONE (local tests; tablet run is test 7): `apkdelta --check [app ...]` in apkdelta 0.5.0 (2026-12-08T10:05Z, decisions.md).
3a. DONE (local tests; tablet runs are tests 1-9): one command `apd` with verbs replaces `apkdelta` and `apkpatch` (apd 0.6.0, 2026-12-08T10:55Z, decisions.md).
3b. DONE (local tests): package-manager verbs, aliases, `check` table, `upgrade` menu, fish completions (apd 0.7.0, 2026-12-18T08:40Z, decisions.md).
3c. DONE (local tests): `bin/apd` launcher on PATH replaces the `apd` fish function (apd 0.7.1, 2026-12-18T10:20Z, decisions.md); dotfiles `conf.d/path.fish` puts `~/.local/bin` on PATH.
3d. DONE (local tests): `apd list` (0.8.0, 2026-12-18T10:30Z) and reopen after install carried over from apkdelta 0.3.0 with `patches` merged into `main` (apd 0.9.0, 2026-12-18T10:32Z, decisions.md); 119 tests pass.
4. DONE: Firefox's staged patches live in koedx/apkdelta itself; no apkdelta-patches repo (decisions.md, 2026-12-23).
5. Tablet: install zstd and age, make the age key, set the repo variable `PATCH_AGE_RECIPIENT`, then `apd anchor fenix-nightly URL` with the installed build's archive URL (2016200560 is 2026-12-06-21-27-59), which starts the workflow; then `apd upgrade fenix-nightly`.
5a. DONE: Filen run 8 → run 9 by release patch (test 16).
5b. DONE 2026-12-24: `patches` job live in amvc, tbdm and InExact; the first builds with it published patches from every older dev build kept (4, 9, 4). Next: try one with `apd upgrade` on the tablet. — Sonnet
6. Staged patches (Firefox), per-entry mode of format 2 (decisions.md 2026-12-08T10:14Z): bsdiff with xz streams for changed entries ≥ 1 MiB, reusing bspatch.py, in apkpatch.py's `build()` (the engine behind apd since 0.6.0; `load()` checks the format number); tests in the workspace, then apply time and RAM on the tablet. — Sonnet
7. Optional, after 6 runs on the tablet: Zucchini (NOBITS fix, DEX re-enabled) for .so and .dex entries, with an armv7 applier built on the tablet or in CI. — Opus

## Proposed 2026-12-24, waiting for the user
apd 0.14.0, network failures by kind (the user's stated preference, dotfiles inbox fragment of the same day):
- Today every network error is treated alike: `Remote.stream` retries 4 times (waits 2, 4, 6, 8 s), also for a permanent HTTP error such as 404 and while the tablet is offline; the release metadata request (`http_json`) is not retried at all. Resume, skip-if-verified and atomic rename already work.
- Offline (no route or address; ENETUNREACH, ENETDOWN, or a name lookup that fails without a route): no retries used up; say "offline", wait for the network up to a limit when interactive, else exit 3 with the partial kept.
- Remote (timeout, refused, 5xx, 429): retries with doubling waits and jitter, honouring Retry-After. Permanent (401, 403 without a rate limit, 404, 410): no retry. An expired signed URL (403) still gets a new one.
- Local check without traffic: a UDP `connect()` to a public address sends nothing and fails at once without a route. UNVERIFIED on the tablet, where a VPN-style proxy (SocksDroid) can keep a route up while Bluetooth is down.

## Patch size against age of the base, measured 2026-12-30T06:14Z (Claude workspace)
Firefox Nightly armeabi-v7a, today's staged-patch format (zstd -22), before encryption; target 2026-12-29T09 (versionCode 2016204880, 137.9 MB). The 23-day value is from the workflow run of 2026-12-29.

| Base is older by | 12 h | 1 day | 2 days | 4 days | 7 days | 14 days | 23 days |
|---|---|---|---|---|---|---|---|
| Direct patch | 15.9 MB | 24.8 MB | 25.1 MB | 24.4 MB | 27.7 MB | 33.6 MB | 38.2 MB |

- Chain of daily patches over the same 4 days: 17.0 + 22.7 + 21.8 + 24.8 = 86.2 MB, against 24.4 MB direct.
- Fenix versionCodes rise by 8 per hour of build time: 8 builds checked, each within an hour of its archive directory name. An installed versionCode is enough to find the archive build; its SHA-256 then proves it.
- Each patch took 150 to 221 s with two running at once on 2 cores.

## Range delta against release patch, every kept build, measured 2026-12-30T09:36Z
From each build to the next one kept, unchanged entries of 64 KiB or more taken from the old APK:

| App | Updates | Range delta saves | Patches of the newer build |
|---|---|---|---|
| amvc | 4 | 68% three times, 1% once | 0.02 to 0.56 of 9.9 MB |
| tbdm | 9 | 0 to 3% | 0.02 to 0.98 of 5.4 MB |
| InExact | 4 | 0% | 0.26 to 0.51 of 5.1 MB |

All 17 newer builds carry patches. Filen run 8 → run 9: 3% (above).

## Proposed 2026-12-30T09:36Z, waiting for the user
Drop the range delta in apd and in SoftFog Core: a patch, else the full APK.
- Goes: planning, coalescing, its part of the cost model, assembly from two sources, the seed-speed rates.
- Stays: resuming downloads with Range, the certificate shown before a first install, reading the installed APK for patches (Firefox and release patches), the memory of a failed patch.
- Price: an update without a fitting patch is a full download. An app without patches of its own (none configured) would lose its only saving.
- Before the network work (apd 0.14.0 above), which then has fewer transfers to cover.
