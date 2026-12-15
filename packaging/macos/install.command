#!/bin/bash
#
# AirMan macOS setup: run this once after downloading.
#
# AirMan is not signed with an Apple Developer certificate, so macOS tags it with a
# "quarantine" flag on download and then refuses to open it ("AirMan is damaged and
# can't be opened" or "unidentified developer"). Nothing is damaged: that is what
# Gatekeeper shows for every unsigned app. This script removes the flag (the `xattr`
# line you would otherwise type yourself), optionally moves the app to /Applications
# and starts it.
#
# If double-clicking this file is blocked too, run it from the Terminal instead; a
# script started that way is never blocked:
#
#     bash install.command
#
# No `set -e`: a declined copy to /Applications must not stop the rest.

cd "$(dirname "$0")" || { echo "Could not enter the script's folder."; exit 1; }

APP="AirMan.app"
if [ ! -d "$APP" ]; then
    echo "X  $APP is not in this folder:"
    echo "   $(pwd)"
    echo "   Unzip the whole download first, then run this script from inside it."
    exit 1
fi

echo "->  Removing the quarantine flag from $APP ..."
# -r: the flag sits on every file inside the app, not only on the folder.
xattr -dr com.apple.quarantine "$APP" 2>/dev/null

TARGET="$(pwd)/$APP"

# Only ask when someone can answer (double-clicked or an interactive terminal).
if [ -t 0 ]; then
    printf "->  Move AirMan.app to /Applications? [Y/n] "
    read -r answer
    case "$answer" in
        [Nn]*)
            echo "    Keeping it here."
            ;;
        *)
            echo "    Copying to /Applications ..."
            rm -rf "/Applications/$APP"
            if cp -R "$APP" /Applications/ 2>/dev/null; then
                xattr -dr com.apple.quarantine "/Applications/$APP" 2>/dev/null
                TARGET="/Applications/$APP"
            else
                echo "    !  Could not copy to /Applications (permissions?), starting it here instead."
            fi
            ;;
    esac
fi

echo "->  Starting AirMan ..."
if open "$TARGET"; then
    echo "OK  Done. AirMan shows a note icon in the menu bar. Allow \"Local Network\""
    echo "    access when macOS asks, or AirMan finds no speakers."
else
    echo "!  'open' failed. Try it directly:"
    echo "     open \"$TARGET\""
    exit 1
fi
