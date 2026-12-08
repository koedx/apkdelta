# apd.fish - fish entry point for apd.py (koedx/apkdelta; see docs/design.md)
# Needs: python3 (3.11+), adb (pkg install android-tools) connected to the tablet itself;
#        for patches apps also zstd, age and gh (pkg install zstd age gh).
# Usage: apd check [app ...]          installed vs latest; no prompts; exit 100 if updates
#        apd update [app ...]         update what check flags (default: all apps); one [y/N]
#        apd install <app> [tag]      a given release, a first install, or the latest
#        apd anchor <app> <url>       patches app: anchor CI to the installed build
#        apd apply <file>             rebuild and install from a local .apkpatch(.age)
#        apd <verb> -h                that verb's options
# Autoload: link this file into ~/.config/fish/functions/. Overrides: APKDELTA_HOME (clone),
# APKDELTA_APKS (cache root), APKDELTA_APPS (config directory), APKPATCH_AGE_KEY (age identity).

function apd --description 'Check, update and install APKs by range delta or binary patch'
    set -l home ~/dev/apkdelta/repo
    set -q APKDELTA_HOME; and set home $APKDELTA_HOME
    if not test -f $home/apd.py
        set_color red; echo "missing $home/apd.py (set APKDELTA_HOME to the clone)"; set_color normal
        return 2
    end
    python3 -I $home/apd.py $argv
end
