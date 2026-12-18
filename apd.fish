# apd.fish - fish entry point for apd.py (koedx/apkdelta; see docs/design.md)
# Needs: python3 (3.11+), adb (pkg install android-tools) connected to the tablet itself;
#        for patches apps also zstd, age and gh (pkg install zstd age gh).
# Usage: apd check [app ...]            (c)     installed vs target, full vs fetch size; exit 100 if updates
#        apd upgrade [app ...]          (u, up) pick from a menu (no names) or [y/N] for the named apps
#        apd install <app> [tag] | FILE (i)     a release, a first install, or a local .apkpatch(.age)
#        apd anchor <app> <url>         (a)     patches app: anchor CI to the installed build
#        apd <verb> -h                  that verb's options; completions: completions/fish/apd.fish
# Autoload: link this file into ~/.config/fish/functions/. Overrides: APKDELTA_HOME (clone),
# APKDELTA_APKS (cache root), APKDELTA_APPS (config directory), APKPATCH_AGE_KEY (age identity).

function apd --description 'Check, upgrade and install APKs by range delta or binary patch'
    set -l home ~/dev/apkdelta/repo
    set -q APKDELTA_HOME; and set home $APKDELTA_HOME
    if not test -f $home/apd.py
        set_color red; echo "missing $home/apd.py (set APKDELTA_HOME to the clone)"; set_color normal
        return 2
    end
    python3 -I $home/apd.py $argv
end
