# apkdelta (`apd`)

Install or update an APK from a GitHub release over a slow connection. An update is rebuilt from the
installed APK plus a patch or the byte ranges that changed, then checked against the release's SHA-256 digest.
Built for Termux + fish on an Android tablet that reaches itself over loopback adb.

## Set up (Termux, fish)

Needs `python` (3.11 or newer), `android-tools` and `git`; for patches apps also `zstd`, `age` and `gh`.

```fish
git clone --progress https://github.com/koedx/apkdelta ~/dev/apkdelta/repo
mkdir -pv ~/.local/bin ~/.config/fish/completions
ln -sv ~/dev/apkdelta/repo/bin/apd ~/.local/bin/apd
ln -sv ~/dev/apkdelta/repo/completions/fish/apd.fish ~/.config/fish/completions/apd.fish
```

`~/.local/bin` must be on PATH (koedx/dotfiles `conf.d/path.fish` does it; otherwise `fish_add_path ~/.local/bin`).

## Use

```fish
apd list                       # (l, ls) configured apps, installed build, cached tags; offline
apd check                      # (c) table: installed, target, full vs fetch size, saving; exit 100 if any
apd upgrade                    # (u, up) pick from a numbered menu which apps to upgrade
apd upgrade filen --dry-run    # one app's plan, then stop
apd upgrade --open             # reopen apps after installing (default: only those that were running)
apd install filen apk-7153fce-run6   # (i) a given tag; works offline if cached
apd install ./x.apkpatch.age   # a local patch file
apd <verb> -h                  # a verb's options; Tab completes verbs, apps, cached tags, options
```

Each app in `apps/` updates one way: from GitHub release assets (most apps), by a patch the release carries
for the installed build, a range delta or a full download, whichever is cheapest; or by binary patches staged by CI as releases of this repo (Firefox Nightly: `apps/fenix-nightly.toml`; first install
by hand, then `apd anchor fenix-nightly URL`). A delta is used only when it is cheaper than a full download
(docs/design.md "Worth-it gate"). Options: `--full`, `--delta`, `--no-install`, `--serial S`.

Private repos (`private = true`) need a GitHub token: `gh auth login` once (`pkg install gh`),
or `set -gx GH_TOKEN …` with a token that can read the repo.

No adb device? `apd upgrade` and `apd install` say why. If USB debugging is just switched off, they offer to
open Developer options and go on once it is back; after a reboot, a second device must run `adb tcpip 5555`.

Behavior: [docs/design.md](docs/design.md). What is untested: [docs/status.md](docs/status.md).

## Test

```fish
python3 -m unittest discover -s tests   # APD_TEST_FISH=/path/to/fish for the completion tests
```
