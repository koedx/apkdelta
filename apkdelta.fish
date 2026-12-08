# apkdelta.fish - fish entry point for apkdelta.py (see docs/design.md)
# Needs: python3 (3.11+), adb (pkg install android-tools) connected to the tablet itself.
# Usage: apkdelta <app> [tag] [--dry-run] [--full|--delta] [--no-install] [--serial S]
#        apkdelta --check [app ...]   (no prompts; exit 100 when an update is available)
# Autoload: link this file into ~/.config/fish/functions/. Overrides: APKDELTA_HOME (clone),
# APKDELTA_APKS (cache root), APKDELTA_APPS (config directory).

function apkdelta --description 'Delta-install an APK from a GitHub release'
    set -l home ~/dev/apkdelta/repo
    set -q APKDELTA_HOME; and set home $APKDELTA_HOME
    if not test -f $home/apkdelta.py
        set_color red; echo "missing $home/apkdelta.py (set APKDELTA_HOME to the clone)"; set_color normal
        return 2
    end
    python3 -I $home/apkdelta.py $argv
end
