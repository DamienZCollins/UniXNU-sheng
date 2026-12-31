#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Run only on the target Mac, in the logged-in user's session.
set -eu
umask 077
[ "$(uname -s)" = Darwin ] || { echo 'macOS is required.' >&2; exit 1; }
uid=$(id -u)
[ "$uid" != 0 ] || { echo 'Run as the console user, without sudo.' >&2; exit 1; }
case "$HOME" in /*) ;; *) echo 'A user home directory is required.' >&2; exit 1 ;; esac
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
dir="$HOME/Library/Application Support/Sheng/Rotation"
label=org.unixnu.sheng-rotated
exe="$dir/sheng-rotated"
plist="$HOME/Library/LaunchAgents/$label.plist"
domain="gui/$uid"
job="$domain/$label"
ambient_job() {
    label=org.unixnu.sheng-ambient
    plist="$HOME/Library/LaunchAgents/$label.plist"
    job="$domain/$label"
}
plutil=/usr/bin/plutil
installed() {
    [ -x "$exe" ] || { echo 'Run sh manage.sh build first.' >&2; exit 1; }
}
running() { launchctl print "$job" >/dev/null 2>&1; }
stop_job() {
    if running; then launchctl bootout "$job"; fi
}
standalone() {
    installed
    if running; then echo 'Run sh manage.sh stop first to avoid two rotation clients.' >&2; exit 1; fi
}
case "${1-}" in
    build)
        mkdir -p "$dir"
        new=$(mktemp "$dir/.sheng-rotated.XXXXXXXX")
        trap 'rm -f "$new"' EXIT
        xcrun --sdk macosx clang -std=c11 -arch arm64 -O2 -Wall -Wextra -Werror \
            -mmacosx-version-min=13.0 -D_DARWIN_C_SOURCE -I"$here/../../package" \
            "$here/sheng-rotated.c" -framework CoreGraphics -framework CoreFoundation \
            -framework IOKit -o "$new"
        chmod 700 "$new"
        codesign --force --sign - --identifier "$label" "$new"
        codesign --verify --strict "$new"
        mv -f "$new" "$exe"
        printf '%s\n' "$exe"
        ;;
    probe) installed; exec "$exe" --probe ;;
    panel-info) installed; exec "$exe" --panel-info ;;
    override)
        installed
        [ -n "${2-}" ] || { echo 'Choose an empty staging directory.' >&2; exit 2; }
        new=$(mktemp "$dir/.identity.XXXXXXXX")
        trap 'rm -f "$new"' EXIT
        "$exe" --panel-info > "$new"
        python3 "$here/../../scripts/build-display-override.py" "$2" --identity "$new"
        ;;
    observe) standalone; exec "$exe" --observe ;;
    set) standalone; exec "$exe" --set "${2-}" ;;
    reset) standalone; exec "$exe" --set 0 ;;
    ambient) ambient_job; standalone; exec "$exe" --ambient ;;
    warm)
        installed
        case "${2-}" in ''|*[!0-9]*|????*) exit 2 ;; esac
        [ "$2" -le 100 ] || exit 2
        ambient_job
        stop_job
        rm -f "$plist"
        exec "$exe" --warm "$2"
        ;;
    enable|enable-compensation|enable-ambient)
        installed
        if [ "$1" = enable-ambient ]; then ambient_job; else "$exe" --probe; fi
        mkdir -p "$HOME/Library/LaunchAgents"
        new=$(mktemp "$HOME/Library/LaunchAgents/.$label.XXXXXXXX")
        trap 'rm -f "$new"' EXIT
        "$plutil" -create xml1 "$new"
        "$plutil" -insert Label -string "$label" "$new"
        "$plutil" -insert ProgramArguments -xml '<array/>' "$new"
        "$plutil" -insert ProgramArguments.0 -string "$exe" "$new"
        if [ "$1" = enable-ambient ]; then
            "$plutil" -insert ProgramArguments.1 -xml '<string>--ambient</string>' "$new"
        else
            "$plutil" -insert ProgramArguments.1 -xml '<string>--auto</string>' "$new"
        fi
        if [ "$1" = enable-compensation ]; then
            "$plutil" -insert ProgramArguments.2 -xml '<string>--compensate</string>' "$new"
        fi
        "$plutil" -insert RunAtLoad -bool YES "$new"
        "$plutil" -insert LimitLoadToSessionType -string Aqua "$new"
        "$plutil" -lint "$new"
        stop_job
        mv -f "$new" "$plist"
        launchctl bootstrap "$domain" "$plist"
        ;;
    stop) stop_job ;;
    start) installed; running || launchctl bootstrap "$domain" "$plist" ;;
    disable) stop_job; rm -f "$plist" ;;
    disable-ambient) ambient_job; stop_job; rm -f "$plist" ;;
    uninstall)
        stop_job
        rm -f "$plist"
        ambient_job
        stop_job
        rm -f "$plist" "$exe"
        rmdir "$dir" 2>/dev/null || :
        ;;
    *)
        echo 'usage: sh manage.sh build|probe|panel-info|override DIR|observe|set DEG|reset|warm LEVEL|ambient|enable-ambient|disable-ambient|enable|enable-compensation|stop|start|disable|uninstall' >&2
        exit 2
        ;;
esac
