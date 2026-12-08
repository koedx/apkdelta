# apkdelta (`apd`)

Install or update an APK from a GitHub release over a slow connection. An update is rebuilt from the
installed APK plus the byte ranges that changed, then checked against the release's SHA-256 digest.
Built for Termux + fish on an Android tablet that reaches itself over loopback adb.

## Set up (Termux, fish)

Needs `python` (3.11 or newer), `android-tools` and `git`; for patches apps also `zstd`, `age` and `gh`.

```fish
git clone --progress https://github.com/koedx/apkdelta ~/dev/apkdelta/repo
mkdir -pv ~/.config/fish/functions
ln -sv ~/dev/apkdelta/repo/apd.fish ~/.config/fish/functions/apd.fish
```

## Use

```fish
apd check                      # every app: installed vs latest, what an update would fetch; exit 100 if any
apd update                     # update every app that has an update: one prompt for the batch
apd update filen --dry-run     # show one app's plan and stop
apd install filen apk-7153fce-run6   # a given tag; works offline if cached
apd <verb> -h                  # a verb's options
```

Each app in `apps/` updates one way: range deltas against GitHub release assets (most apps), or binary
patches staged by CI in koedx/apkdelta-patches (Firefox Nightly: `apps/fenix-nightly.toml`; first install
by hand, then `apd anchor fenix-nightly URL`). A delta is used only when it is cheaper than a full download
(docs/design.md "Worth-it gate"). Options: `--full`, `--delta`, `--no-install`, `--serial S`.

Private repos (`private = true`) need a GitHub token: `gh auth login` once (`pkg install gh`),
or `set -gx GH_TOKEN …` with a token that can read the repo.

Behavior: [docs/design.md](docs/design.md). What is untested: [docs/status.md](docs/status.md).

## Test

```fish
python3 -m unittest discover -s tests
```
