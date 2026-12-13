# Status — 2026-12-13T08:10Z

## UNVERIFIED claims
- Reopening after install (0.3.0): `pidof` and `monkey` over loopback adb on the tablet open the app again. Test: `apkdelta tbdm` with TBxDM open.
- Where the long install wait goes (signature verification and dex optimization after the last byte) is inferred, not measured.
- On the tablet: the verification-failure fallback; later runs defaulting to full after a recorded delta failure; `--delta` retrying and clearing the record.
- Delta savings for publishers other than koedx/filen-apk-armv7.

## Verified on the tablet
| Test | Result | Time |
|---|---|---|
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
| 9 private repo (koedx/tbdm, 0.2.1) | pass: token from `gh auth token`, run-number rule picked dev-ca0e3bf-run10, delta of 2.8 MB in 2 range requests through the API asset URL, digest verified, install Success, versionName 0.3.0 | 2026-12-02T10:56Z |

Test 5 detail: `adb kill-server` during the copy ended `adb exec-out` with exit status 0 after 36584960 of 154145972 bytes, so only the length check caught the failure. A later `adb devices` showed `emulator-5554` online again.

## Verified in the workspace (Linux, not the tablet), 2026-11-29
- 28 local tests pass (tests/).
- Real release assets, real CDN, fake adb serving the real run-5 APK as seed: dry-run plan identical to filen_delta (77.9 MB from the seed in 5 segments, 76.4 MB in 6 ranges). Ctrl-C at 30.5 MB, rerun resumed and fetched 70.2 MB; result matched the run-6 sha256.
- Certificate fingerprint of the real run-6 APK matched androguard.
- Both source bugs reproduced against filen_delta.py (spec 17) with a mock server: a rerun after interruption truncates the .part; a complete bad .part fails forever with --full without fetching anything.

## Known issues
- After a seed failure rolls the partial back, `.part.json` keeps `seed: true` even when no seed bytes remain (found by reading the code). If a later run's verification of that partial failed, state.json would blame seed bytes. Not fixed.

## Tablet test plan (parity with filen_delta)
1. `apkdelta filen --dry-run`
2. With run 6 installed and an empty cache, `apkdelta filen apk-7153fce-run6`: delta from the same version, about 0.1 MB to fetch. Covers delta, progress bar, verify, install.
3. Rerun the same command with the network off: cached install.
4. Full download and resume (154 MB): `apkdelta filen <tag> --full --no-install` on an uncached tag, Ctrl-C partway, rerun.
5. Seed failure fallback: run `adb kill-server` during an assembly. It records a delta failure; clear it with `--delta`.

## Next steps (ordered)
1. DONE: tablet clone switched to main (2026-12-01T10:25Z); test directories removed.
2. DONE: tools/delta retired in koedx/filen-apk-armv7 and its build-ci.md points at apkdelta (commit 440e591, 2026-12-01).
