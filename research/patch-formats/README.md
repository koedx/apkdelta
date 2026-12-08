# Patch-format research (2026-12-08)

Scripts behind docs/status.md "Patch-format study". Workspace only; nothing here runs on the tablet.

- `build-zucchini.sh SRC OUT`: builds Mozilla's vendored standalone Zucchini with plain clang++. SRC is a sparse checkout of mozilla-firefox/firefox with `third_party/zucchini`, `third_party/abseil-cpp` and `third_party/googletest/googletest/include`. Set `EXTRA="-DMOZ_ZUCCHINI -DHAVE_64BIT_BUILD"` on 64-bit hosts (drop `HAVE_64BIT_BUILD` for armv7).
- `zucchini-nobits.patch`: gives SHT_NOBITS sections no file range, so lld-linked ELFs with `.relro_padding` (Firefox libxul.so) are recognised.
- DEX support: copy `disassembler_dex.cc`, `disassembler_dex.h` and `type_dex.h` from chromium/chromium at the revision in `third_party/zucchini/chromium/moz.yaml` (b6d2f6e) into `chromium/components/zucchini/`, set `ENABLE_DEX` to 1 in `chromium-shim/components/zucchini/buildflags.h`, add `disassembler_dex.cc` to `moz.build` SOURCES, and add `-I SRC` to EXTRA.
- `zucchini-keep-multidex.patch`: with `ZUCCHINI_KEEP_MULTIDEX=1`, keeps DEX matches when an archive holds several .dex files (whole-APK patches).
- `zucchini_impose.py OLD.apk NEW.apk`: prints a `-impose=` list pairing stored .dex/.so entries by name.
- `bsdiff_xz_study.py SEED.apk TARGET.apk APKPATCH_DIR`: per changed entry, today's zstd part vs bsdiff4 streams with xz/bz2 (needs `pip install bsdiff4`).
- `stdlib_add_bench.py`: speed of the plain-Python bytewise add (the bspatch inner step).
