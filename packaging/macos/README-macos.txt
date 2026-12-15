AirMan for macOS
================

AirMan is not signed with an Apple Developer certificate. On the first start macOS
therefore refuses it with

    "AirMan" is damaged and can't be opened. You should move it to the Bin.

or with a note about an "unidentified developer". Nothing is damaged: Gatekeeper shows
this for every app that carries the download "quarantine" flag and has no signature it
knows.


Quick start (recommended)
-------------------------

Unzip the download, then run the included setup script once. In the Terminal, in the
unzipped folder:

    bash install.command

It removes the quarantine flag, offers to move AirMan.app to /Applications and starts
it. A script started with `bash ...` is never blocked by Gatekeeper, so this always
works. (Double-clicking install.command in the Finder works too; if that is blocked,
use the line above.)


Doing it by hand
----------------

    xattr -dr com.apple.quarantine AirMan.app        # the step that unblocks it
    mv AirMan.app /Applications/
    open /Applications/AirMan.app

Unzipping does NOT remove the flag: macOS copies it from the downloaded file onto the
unzipped app, whether you unzip in the Finder or in the Terminal. The `xattr` line is
the whole workaround, and it is what install.command runs for you.


After the start
---------------

- AirMan shows a note icon in the menu bar (no window). The menu opens the web page,
  the settings and the password dialog.
- Allow "Local Network" access when macOS asks. Without it AirMan finds no speakers.
  Changed your mind? System Settings -> Privacy & Security -> Local Network.
- On the first start AirMan asks for a web password and offers to install ffmpeg
  (with Homebrew, https://brew.sh) and Deno.
- Its data lives in ~/Library/Application Support/AirMan.


Which file?
-----------

- AirMan-macos-arm64.zip: Macs with Apple silicon (M1 and newer)
- AirMan-macos-x64.zip: Macs with an Intel processor


Why it is not signed
--------------------

Signing needs a paid Apple Developer account, and notarising uploads every build to
Apple. Until then, removing the quarantine flag (install.command, or the xattr line
above) is the whole workaround.
