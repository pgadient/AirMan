# Changelog

## 0.1.54

- Windows: questions from the tray menu really take clicks and focus now. The
  menu's actions run on their own, after Windows has finished handing over the
  click on the icon (a window opened before that showed, but ignored clicks)

## 0.1.53

- Windows: the questions and messages of the tray icon (e.g. "Stop the
  background server…?") take clicks and Enter again; they are Windows' own
  message boxes now

## 0.1.52

- The background server's icon no longer offers "Hide this icon": hidden, it
  could only come back by starting AirMan again

## 0.1.51

- Release again with the program for Intel Macs (a test assumed Spotify's
  Soloist exists for every system; the program itself is unchanged)

## 0.1.50

- Background server (Windows): **Restart AirMan** and **Quit AirMan** in its icon
  work now. The server runs under its own Windows logon, so the icon may not end
  it; it leaves the server a note in the data folder instead, and the server
  restarts or quits itself
- Restarting AirMan (tray menu, settings, updates) starts a clean copy of the
  program; before, the new copy could miss its files and hang
- **Security**: only your own user (plus SYSTEM and administrators) may use the
  data folder. Next to AirMan.exe it inherited "every signed-in user may change"
  from the drive, which let other users of the computer read the certificate
  key or change the password file. The control note is read only if it is short

## 0.1.49

- **Automatic updates are off by default** (new installations): AirMan still looks
  for a new version once a day, but only tells you in the tray; you install it
  with *Check for updates*. A hint on the setting explains how often it checks
  and what "on" does. Settings saved before keep their choice
- Switching to the background server: the closing message no longer hangs
  (it closes by itself after 15 s)
- Tray menu: **Restart AirMan**. As a background server (Windows), AirMan now
  keeps an icon after logging in: open, restart or quit the server, or switch
  back to the tray program
- Computers with a very long name (some Macs) could not create the HTTPS
  certificate on the first start; fixed
- **Security** (Windows): AirMan calls Windows' own tools (schtasks, taskkill,
  icacls, PowerShell, and cmd at the admin prompt) by their full path, so a
  program of the same name in another folder can never run in their place

## 0.1.48

- **librespot removed**: Spotify plays through Spotify's own player Soloist only.
  librespot needed the client ID of Spotify's own app and Spotify refused it for
  newer accounts anyway. Its sign-in in the data folder can be deleted
- AirMan asks Spotify only for what the search needs (no more playback control)
- README: legal note on Spotify, YouTube and other trademarks
- Updated: yt-dlp 2026.12.6 (YouTube keeps working), Pillow 13, certifi, setuptools
- **Security**: Brotli 1.2.1 fixes an out-of-bounds write in its decoder
  (GHSA-9v8h-qqgm-4m35), used when web servers send compressed answers

## 0.1.47

- The log notes trouble of the audio stream itself: speakers asking for lost
  packets again (network), packets sent too late (server), and how much of the
  speakers' 1.5 s buffer is already used up when a song starts

## 0.1.46

- **Less crackling after long runs** (Windows): the audio goes out paced by the
  precise clock, the speakers get the exact time when they ask for it, timers wake
  up within 1 ms, and Windows no longer slows AirMan down to save power while it
  sits in the tray
- The log notes when the server stalls, and once an hour how it is doing, to find
  the cause if a speaker still crackles

## 0.1.45

- Speakers taken out of a playing group (🔗) **stay out** after a restart of
  AirMan and when the group continues; only something new takes all of them again
- The title above the shown device reads "Current selection" (it can also be a
  group)
- Classic look at night: cards a little lighter, so their outline is visible

## 0.1.44

- The page shows **one device**; the "Switch device" button atop its card opens the
  device list as a fly-in. The list shows what each one plays and pauses or
  continues it with one tap; every phone keeps its own choice. The "Now playing"
  box on top lists every device or group that plays; a tap shows it. Pinning,
  dragging and folding the cards are gone (the list keeps the order chosen before)
- **The search fills the screen**: on the page there is only a search button; a tap
  opens the search with the keyboard ready. It stays open until the grey ✕ (or
  the phone's back button) closes it or a song was given to a device, which is
  then shown
- **"Show more"** below the results loads further YouTube, radio and Spotify hits
- When choosing where to play, the device shown comes first

## 0.1.43

- Spotify search finds **albums** too; an album plays from its first song to its
  last like a playlist. Songs, albums and playlists show their cover (fetched by
  AirMan from Spotify's image server, like the YouTube previews)
- Soloist refuses to start in a Windows session whose Remote Desktop window was
  closed (Windows gives it no sound device there, so it paused after a few
  seconds) and says how to fix it
- A Spotify song that paused while AirMan jumped to its resume point now ends
  instead of staying silent

## 0.1.42

- While a group plays, the chain next to each of its speakers takes that speaker out
  of this playback only, so it can play something else; tapping the open chain takes
  it back. The group itself stays as it is
- The macOS downloads contain `install.command`, which clears the download
  quarantine of the unsigned app once and starts it, and `README-macos.txt`
- The Windows program from GitHub includes `airman-capture`, so Soloist works
  there without building it yourself

## 0.1.41

- A Frontier Silicon radio (e.g. Teufel Radio 3sixty) goes back to DAB and to standby
  10 s after AirMan stopped playing on it, unless someone switched it to another
  source meanwhile

## 0.1.40

- **DLNA speakers** (preview): internet radios and other DLNA/UPnP renderers that
  play uncompressed PCM show up as speakers, e.g. the Teufel Radio 3sixty. They play
  everything the AirPlay speakers play, also in groups (a few seconds behind). The
  renderer fetches the song from AirMan through an address that only it may use and
  only while the song plays. Frontier Silicon radios are switched on from standby
  (factory PIN 1234)

## 0.1.39

- A thin frame around the groups and the speakers shows what their − / + hides

## 0.1.38

- The − / + next to "Groups" and "Speakers" hides or shows the whole section
  (with the number of cards while hidden), instead of folding every card

## 0.1.37

- A group card has its own 🔒 that locks or unlocks all its volume sliders at once;
  the locks on the speakers' own cards no longer block them there

## 0.1.36

- "Stop all" button at the top: stops every speaker that plays (asks first)
- **Named groups** 🔗 replace the group numbers: make groups such as "Upstairs" in
  the new groups view and pick their speakers. A group plays like one speaker (also
  as the target of a timer or when choosing a song) and shows the volume of each of
  its speakers. A speaker can be in several groups; speakers are only joined while
  the group plays. Starting something on one of them lets the group play on without
  it; starting the group takes its speakers back. Existing groups become "Gruppe 1",
  "Gruppe 2", ...
- Groups and speakers each have their own heading that folds or opens all their
  cards at once
- On narrow phones the groups and timers buttons show only their icon

## 0.1.35

- Speaker cards fold with − and open with + at the top left
- Cards are moved by dragging the ☰ handle instead of the arrows; all cards fold
  while dragging so the list stays short
- The timers button sits next to the simple/playlist switch

## 0.1.34

- The search field has a ✕ to clear it; Escape clears it too
- A long press on the group button takes the speaker out of its group

## 0.1.33

- Seeking in Spotify songs works: AirMan waits until Soloist really plays, jumps,
  checks that it jumped and stays silent until then (it used to start over)
- **Autostart** in the tray settings: off, after logging in (tray icon), or as a
  background server that starts with the computer, also without anybody logged in
  (Windows: one admin confirmation; Linux: systemd user service)
- New `--headless` start option: no window, no questions
- **Timers** (⏰): play something on a speaker on chosen weekdays, from a start time
  to an optional stop time, e.g. radio SRF 1 Mon–Fri 07:30–07:45, optionally with a
  volume; does not interrupt music that already plays (can be switched off). New view
  at the bottom of the page; "⏰ Timer…" when choosing a song or station
- Speaker cards can be pinned to the top 📌, moved up and down ▲▼ and folded ▾ (kept
  per device)

## 0.1.32

- Fixed unpacking the Soloist download on Windows ("internal server error" when pairing)

## 0.1.31

- The Soloist setup shows even when librespot was signed in before (it stayed hidden)

## 0.1.30

- Soloist API keys with an underscore (Spotify's "spak_…" keys) are accepted

## 0.1.29

- **Spotify Soloist** (preview): Spotify's own player, for accounts librespot can not
  play (Spotify refuses them the audio key). Enter your own Soloist API key once and
  pair in the Spotify app. AirMan downloads Soloist from Spotify itself, checks
  Spotify's signature and fetches a new build before the old one expires (90 days)
- Soloist's sound is recorded for the speakers: on Windows 10 build 20348+ and
  Windows 11 only Soloist itself (new helper `airman-capture`), on older Windows such
  as Server 2019 everything the output device plays; on Linux through a silent
  PipeWire output; on macOS through a loopback device such as BlackHole
- Windows records after its own output volume: play to an output nobody listens to
  (e.g. HDMI) at 100 %

## 0.1.28

- Spotify playback: the AirMan player signs in once for itself, as Spotify refuses
  the AirMan login there. Either pick "AirMan" in the Spotify app on the home
  network (pairing), or sign in with a link and paste the final address (works
  away from home too). No password is stored

## 0.1.27

- The Spotify tab asks to connect once more when an older login may only search

## 0.1.26

- **Spotify playback** (preview): songs and playlists play on the speakers through
  librespot, an open-source Spotify Connect receiver (Premium needed; put
  `librespot` next to AirMan or in its `bin` folder). Connect your account once
  more, so Spotify allows playing

## 0.1.25

- The login page has the style, language and day/night buttons too

## 0.1.24

- The simple/playlist switch sits above the search field; larger search icon

## 0.1.23

- The buttons at the top are icons only again; the style button shows a smiley
  (playful) or the note (modern)

## 0.1.22

- The modern design is now the default; the playful one with the mascot is one tap away
- The buttons at the top carry a word below the icon (style, language, day/night)
- New program, tray and home screen icon: the note on a blue square

## 0.1.21

- **Classic design**: a plain, neutral look without mascot and sky (button at the
  top right, kept per device); its logo is the note without a face

## 0.1.20

- The volume lock button is easier to see: framed when open, filled when locked
- **Spotify search** (preview): connect your Spotify account once on Spotify's own
  page (AirMan stores no password) and search songs and playlists next to YouTube;
  playing them follows in a later version

## 0.1.19

- **Volume lock** 🔒 per speaker against accidental changes (e.g. a tap on the
  volume bar in some Android browsers)
- Fixed the macOS and Linux programs (missing from 0.1.18): the build stopped on a
  test that only passed on Windows; file references with a backslash are now
  refused everywhere
- Windows on ARM uses the x64 program (emulated) with native ARM64 ffmpeg and Deno
- Releases written by hand on GitHub get the program files added

## 0.1.18 – first public release

Play YouTube, internet radio and your own music on AirPlay speakers (HomePod,
Apple TV) from a simple web page in your home network.

- **Multiroom groups**: speakers with the same group number play in sync; play,
  skip and stop apply to the whole group, volume stays per speaker
- **Stereo pairs** of HomePods as one speaker, with balance and left/right test
- **Apple TV** as a target, paired once with the PIN shown on the TV
- **One-tap replay**, continue where it stopped, sleep timer with fade-out (up to 4 h)
- **Offline library**: YouTube songs are kept and play without internet;
  upload your own music from the phone
- **Simple or playlist mode**, day/night look, 7 languages
- **Private**: home network only, password, HTTPS; optional plain-HTTP port for
  old devices
- **Programs for Windows, macOS and Linux** (x64 and ARM); on the first start
  AirMan offers to install missing helpers (ffmpeg, Deno)
- **Automatic updates** for the Windows program

AI-generated with Claude, tested on real HomePods. See the
[README](README.md#made-with-ai).
