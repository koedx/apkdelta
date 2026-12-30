# apkdelta — project instructions

Principles and invariants only. The spec is `docs/`: read `docs/index.md`, then `docs/status.md`, each session.

## Global rules
The user's global workflow is canonical in koedx/dotfiles `docs/workflow/` and applies here. Claude's memory holds a condensed copy: `/preferences.md`, plus the `/rules/*.md` modules it names, each read before that kind of work. If that memory isn't visible in this session, read `docs/workflow/` from the dotfiles repo before starting. This file holds only apkdelta's own rules; never restate global ones here.
- Candidates for the global rules or reference files (a new preference, glossary, wordlist or proper-name entry): when the user agrees, attach koedx/dotfiles and commit one fragment, `docs/inbox/apkdelta-<UTC timestamp>.md`, to `main` (format in `docs/inbox/README.md`), editing nothing else.

## apkdelta
- Never install anything whose SHA-256 doesn't match the release's digest; a release without a digest is not installed.
- After one failed delta for an app, use a full download by default for that app.
- Pruning cached APKs is always prompted, never automatic.
- The tool runs on the tablet itself (Python 3.11+, `android-tools`, loopback adb); tests run there too: `python3 -m unittest discover -s tests`.
- Release conventions for the user's apps (tags, digests, promotion, version bumps) are canonical in `docs/design.md`; other repos link there.
- SoftFog Core's in-app updater (koedx/softfog) is apd's counterpart inside the user's apps: a change to how apd downloads or rebuilds an APK says in its decision what Core does about it, and a change to the patch format comes with new `tests/samples/`.
- Apps are added by config (`apps/<app>.toml`), not by code changes.
