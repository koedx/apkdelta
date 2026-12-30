# apd tab completions for fish (koedx/apkdelta). Link to ~/.config/fish/completions/apd.fish.
# Offline and instant: app names come from the config directory, tags from the local cache.
# tests/test_completions.py checks this file against apd's argument parser (verbs, aliases, options).

# The clone this file lives in (through the link), for apps/ when APKDELTA_APPS is not set.
set -g __apd_completion_file (path resolve (status filename))

function __apd_apps_dir
    if set -q APKDELTA_APPS
        echo $APKDELTA_APPS
    else if set -q APKDELTA_HOME
        echo $APKDELTA_HOME/apps
    else
        echo (path dirname (path dirname (path dirname $__apd_completion_file)))/apps
    end
end

function __apd_apps --description 'Configured app names'
    path basename (__apd_apps_dir)/*.toml | path change-extension ''
end

function __apd_tags --description 'Cached tags of an app (installable offline)'
    set -l root ~/dev/apkdelta/apks
    set -q APKDELTA_APKS; and set root $APKDELTA_APKS
    for d in $root/$argv[1]/*/
        for s in $d*.sha256
            if test -e (string replace -r '\.sha256$' '' -- $s)
                string unescape --style=url -- (path basename $d)
                break
            end
        end
    end
end

# Positional words after `apd`, skipping options and their values; the verb first, as its full name.
function __apd_words
    set -l tokens (commandline -xpc)
    set -e tokens[1]
    set -l skip 0
    set -l out
    for t in $tokens
        if test $skip = 1
            set skip 0
            continue
        end
        if contains -- $t --serial --dir --apps --identity --seed-apk --patches --api
            set skip 1
            continue
        end
        string match -q -- '-*' $t; and continue
        if test (count $out) -eq 0
            switch $t
                case list l ls
                    set t list
                case check c
                    set t check
                case upgrade u up
                    set t upgrade
                case install i
                    set t install
                case anchor a
                    set t anchor
            end
        end
        set -a out $t
    end
    printf '%s\n' $out
end

function __apd_verb_is --description 'True if the verb typed (or its alias) is one of the arguments'
    set -l w (__apd_words)
    test (count $w) -gt 0; and contains -- $w[1] $argv
end

function __apd_nargs_is --description 'True if this many positional words follow the verb'
    set -l w (__apd_words)
    test (math (count $w) - 1) -eq $argv[1]
end

complete -c apd -f

# verbs (aliases work too but are not offered)
complete -c apd -n __fish_use_subcommand -a list -d 'Configured apps: kind, source, installed build, cached tags'
complete -c apd -n __fish_use_subcommand -a check -d 'Installed vs target, full vs delta size; exit 100 if updates'
complete -c apd -n __fish_use_subcommand -a upgrade -d 'Upgrade apps with an update (menu, or [y/N] for named apps)'
complete -c apd -n __fish_use_subcommand -a install -d 'A release, a first install, or a local patch file'
complete -c apd -n __fish_use_subcommand -a anchor -d 'Patches app: report the installed build to CI'
complete -c apd -n __fish_use_subcommand -l version -d 'Show the version'
complete -c apd -s h -l help -d 'Show help'

# positional arguments
complete -c apd -n '__apd_verb_is list check upgrade' -a '(__apd_apps)' -d app
complete -c apd -n '__apd_verb_is install; and __apd_nargs_is 0' -a '(__apd_apps)' -d app
complete -c apd -n '__apd_verb_is install; and __apd_nargs_is 0' -a '(__fish_complete_suffix .apkpatch .apkpatch.age)'
complete -c apd -n '__apd_verb_is install; and __apd_nargs_is 1' -a '(__apd_tags (__apd_words)[2])' -d 'cached tag'
complete -c apd -n '__apd_verb_is anchor; and __apd_nargs_is 0' -a '(__apd_apps)' -d app

# options (one line per option; the verbs listed are exactly those that take it)
complete -c apd -n '__apd_verb_is list check upgrade install anchor' -l serial -x -d 'adb serial'
complete -c apd -n '__apd_verb_is list check upgrade install anchor' -l dir -x -a '(__fish_complete_directories)' -d 'Cache root'
complete -c apd -n '__apd_verb_is list check upgrade install anchor' -l apps -x -a '(__fish_complete_directories)' -d 'Config directory'
complete -c apd -n '__apd_verb_is list check upgrade install anchor' -l identity -r -F -d 'age identity file'
complete -c apd -n '__apd_verb_is check upgrade install' -l full -d 'Full download, no delta'
complete -c apd -n '__apd_verb_is check upgrade install' -l delta -d 'Delta even when a full download looks cheaper'
complete -c apd -n '__apd_verb_is upgrade install' -l dry-run -d 'Show the plan and stop'
complete -c apd -n '__apd_verb_is upgrade install' -l no-install -d 'Download (and rebuild) and verify only'
complete -c apd -n '__apd_verb_is upgrade install' -l open -d 'Open the app after installing'
complete -c apd -n '__apd_verb_is upgrade install' -l no-open -d "Don't open the app after installing"
complete -c apd -n '__apd_verb_is install' -l no-anchor -d 'Patch file: do not report the install to CI'
complete -c apd -n '__apd_verb_is install' -l seed-apk -r -F -d 'Patch file: seed from local APK(s), not adb'
