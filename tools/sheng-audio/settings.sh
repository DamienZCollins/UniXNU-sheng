#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Only navigate to a named settings pane. macOS owns consent and activation.
set -eu

usage() {
    cat <<'EOF'
Usage: sh settings.sh [--dry-run] voice-control|siri|privacy|speech-privacy

  voice-control   Accessibility > Voice Control. Use the switch to turn it off.
  siri            Siri. Use a keyboard shortcut or disable voice activation.
  privacy         Privacy & Security > Microphone. Review or revoke app access.
  speech-privacy  Privacy & Security > Speech Recognition. Review app access.

Only opens System Settings. No recording or permission change is requested.
EOF
}

preview=0
if [ "${1-}" = --dry-run ]; then
    preview=1
    shift
fi
if [ "$#" -eq 0 ]; then usage; exit 0; fi
if [ "$#" -ne 1 ]; then usage >&2; exit 64; fi
case "$1" in
    voice-control)
        pane='com.apple.Accessibility-Settings.extension?VoiceControl'
        note='Voice Control can keep the microphone active. To end listening, turn off Voice Control in Accessibility.'
        ;;
    siri)
        pane='com.apple.Siri-Settings.extension'
        note='Use the Siri keyboard shortcut for manual activation. Leave voice activation off to avoid ongoing listening.'
        ;;
    privacy)
        pane='com.apple.settings.PrivacySecurity.extension?Privacy_Microphone'
        note='Review individual app access under Privacy & Security > Microphone.'
        ;;
    speech-privacy)
        pane='com.apple.settings.PrivacySecurity.extension?Privacy_SpeechRecognition'
        note='Review individual app access under Privacy & Security > Speech Recognition.'
        ;;
    --help|-h) usage; exit 0 ;;
    *) usage >&2; exit 64 ;;
esac

url="x-apple.systempreferences:$pane"
if [ "$preview" -eq 1 ]; then printf '%s\n' "$url"; exit 0; fi
printf '%s\n' "$note"
if [ "$(uname -s)" != Darwin ] || [ "$(id -u)" = 0 ]; then
    printf '%s\n' 'Run this from a signed-in macOS user session.' >&2
    exit 1
fi
/usr/bin/open -b com.apple.systempreferences "$url" ||
    /usr/bin/open '/System/Applications/System Settings.app'
