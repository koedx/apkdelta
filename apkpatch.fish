# apkpatch.fish - fish entry point for apkpatch.py (see docs/design.md "Patches")
# Needs: python3 (stock zlib), zstd (pkg install zstd), adb, gh for --repo.
# Usage: apkpatch [PATCH] [--repo OWNER/NAME] [--app NAME] [--set-anchor URL] [--no-install] [--serial S]
# Autoload: link this file into ~/.config/fish/functions/. APKDELTA_HOME overrides the clone path.

function apkpatch --description 'Rebuild and install an APK from an .apkpatch file'
    set -l home ~/dev/apkdelta/repo
    set -q APKDELTA_HOME; and set home $APKDELTA_HOME
    if not test -f $home/apkpatch.py
        set_color red; echo "missing $home/apkpatch.py (set APKDELTA_HOME to the clone)"; set_color normal
        return 2
    end
    python3 -I $home/apkpatch.py $argv
end
