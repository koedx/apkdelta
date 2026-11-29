# Status — 2026-11-29T06:27Z

## UNVERIFIED claims
- Nothing has run on the tablet, including: the fish function, progress bar redraw, delta, both fallbacks, first install, pruning.
- The fake adb used in tests matches Android 10 behavior for `pm list packages`, `pm path`, `stat`, `exec-out` and `install`.
- Termux's python is 3.11 or newer on the tablet.
- Delta savings for publishers other than koedx/filen-apk-armv7.
- The live GitHub API with apkdelta (this workspace could reach release downloads but not the API; tests used a mock API with the real tags, sizes and digests).

## Verified in the workspace (Linux, not the tablet), 2026-11-29
- 28 local tests pass (tests/).
- Real release assets, real CDN, fake adb serving the real run-5 APK as seed: dry-run plan identical to filen_delta (77.9 MB from the seed in 5 segments, 76.4 MB in 6 ranges). Ctrl-C at 30.5 MB, rerun resumed and fetched 70.2 MB; result matched the run-6 sha256.
- Certificate fingerprint of the real run-6 APK matched androguard.
- Both source bugs reproduced against filen_delta.py (spec 17) with a mock server: a rerun after interruption truncates the .part; a complete bad .part fails forever with --full without fetching anything.

## Tablet test plan (parity with filen_delta)
0. Until tablet parity passes, the code is on branch `v0.1.0-port`; merge it to main afterwards.
1. `apkdelta filen --dry-run`
2. With run 6 installed and an empty cache, `apkdelta filen apk-7153fce-run6`: delta from the same version, about 0.1 MB to fetch. Covers delta, progress bar, verify, install.
3. Rerun the same command with the network off: cached install.
4. Full download and resume (154 MB): `apkdelta filen <tag> --full --no-install` on an uncached tag, Ctrl-C partway, rerun.
5. Seed failure fallback: run `adb kill-server` from another pane during an assembly. May be hard to time. It records a delta failure; clear it with `--delta`.

## Next steps (ordered)
1. Run the tablet test plan. — user
2. Retire tools/delta in koedx/filen-apk-armv7 and point build-ci.md at apkdelta (that repo's status.md step 8). — Sonnet
