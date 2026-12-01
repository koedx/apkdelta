# Status — 2026-12-01T10:12Z

## UNVERIFIED claims
- On the tablet: first install (including the fake adb's "not installed" answers), pruning.
- On the tablet: a resumed download running to completion and passing verification (full download, or the full download after a seed failure).
- On the tablet: the verification-failure fallback; later runs defaulting to full after a recorded delta failure; `--delta` retrying and clearing the record.
- Delta savings for publishers other than koedx/filen-apk-armv7.

## Verified on the tablet
| Test | Result | Time |
|---|---|---|
| 1 dry run | pass | not recorded |
| 2 delta from the installed run 6, verify, install | pass | 2026-11-30T07:56Z |
| 3 cached install, no download | pass | 2026-12-01T09:40Z |
| 4 full download, interrupt, rerun | partial: interrupted at 8.4 MB, rerun resumed from byte 8388608, then stopped on purpose | not recorded |
| 5 seed failure fallback (`--no-install`) | pass: warning, failure recorded in state.json, full download started from byte 0; stopped at 12.6 MB | 2026-12-01T09:49Z |
| extra: `--no-install` run of run 6 in the test 5 directory | delta pass: 0.3 MB network, verify ok. No partial or failure record was present, so resume was not exercised | 2026-12-01T10:00Z |

Test 5 detail: `adb kill-server` during the copy ended `adb exec-out` with exit status 0 after 36584960 of 154145972 bytes, so only the length check caught the failure. A later `adb devices` showed `emulator-5554` online again.

## Verified in the workspace (Linux, not the tablet), 2026-11-29
- 28 local tests pass (tests/).
- Real release assets, real CDN, fake adb serving the real run-5 APK as seed: dry-run plan identical to filen_delta (77.9 MB from the seed in 5 segments, 76.4 MB in 6 ranges). Ctrl-C at 30.5 MB, rerun resumed and fetched 70.2 MB; result matched the run-6 sha256.
- Certificate fingerprint of the real run-6 APK matched androguard.
- Both source bugs reproduced against filen_delta.py (spec 17) with a mock server: a rerun after interruption truncates the .part; a complete bad .part fails forever with --full without fetching anything.

## Known issues
- After a seed failure rolls the partial back, `.part.json` keeps `seed: true` even when no seed bytes remain (found by reading the code). If a later run's verification of that partial failed, state.json would blame seed bytes. Not fixed.

## Tablet test plan (parity with filen_delta)
0. Until tablet parity passes, the code is on branch `v0.1.0-port`; merge it to main afterwards.
1. `apkdelta filen --dry-run`
2. With run 6 installed and an empty cache, `apkdelta filen apk-7153fce-run6`: delta from the same version, about 0.1 MB to fetch. Covers delta, progress bar, verify, install.
3. Rerun the same command with the network off: cached install.
4. Full download and resume (154 MB): `apkdelta filen <tag> --full --no-install` on an uncached tag, Ctrl-C partway, rerun.
5. Seed failure fallback: run `adb kill-server` during an assembly. It records a delta failure; clear it with `--delta`.

## Next steps (ordered)
1. Decide on the merge into main (test 4 is partial); on merge, drop `-b v0.1.0-port` from README.md and switch the tablet clone to main. — user decides, Sonnet
2. Retire tools/delta in koedx/filen-apk-armv7 and point build-ci.md at apkdelta (that repo's status.md step 8). — Sonnet
