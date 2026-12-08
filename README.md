# apkdelta

Install or update an APK from a GitHub release over a slow connection. An update is rebuilt from the
installed APK plus the byte ranges that changed, then checked against the release's SHA-256 digest.
Built for Termux + fish on an Android tablet that reaches itself over loopback adb.

## Set up (Termux, fish)

Needs `python` (3.11 or newer), `android-tools` and `git`.

```fish
git clone --progress https://github.com/koedx/apkdelta ~/dev/apkdelta/repo
mkdir -pv ~/.config/fish/functions
ln -sv ~/dev/apkdelta/repo/apkdelta.fish ~/.config/fish/functions/apkdelta.fish
```

## Use

```fish
apkdelta filen --dry-run     # show the transfer plan
apkdelta filen               # newest release: one prompt covers download and install
apkdelta filen apk-7153fce-run6   # a given tag; works offline if cached
apkdelta --check             # every app: installed vs latest, what an update would fetch; exit 100 if any
```

Options: `--full`, `--delta` (force a delta the cost model rejects), `--no-install`, `--serial S`.
A delta is used only when it is cheaper than a full download (docs/design.md "Worth-it gate"). Add an app by writing `apps/<app>.toml`.

Private repos (`private = true`, e.g. `amvc`) need a GitHub token: `gh auth login` once (`pkg install gh`),
or `set -gx GH_TOKEN …` with a token that can read the repo.

## Patches (Firefox Nightly)

For apps where range deltas save little, `apkpatch` applies a binary patch staged by CI in
koedx/apkdelta-patches. Needs `zstd` and `gh` as well.

```fish
ln -sv ~/dev/apkdelta/repo/apkpatch.fish ~/.config/fish/functions/apkpatch.fish
apkpatch --repo koedx/apkdelta-patches     # staged patch for the installed build: one prompt
```

Behavior: [docs/design.md](docs/design.md). What is untested: [docs/status.md](docs/status.md).

## Test

```fish
python3 -m unittest discover -s tests
```
