# Media remote: control music over Bluetooth from KOReader

Pairs the Kindle with your phone or PC as a **Bluetooth media remote**:

- buttons are keyboard media keys (Bluetooth HID): play / pause, next,
  previous, volume. Android only obeys AVRCP keys from its audio device, but
  media keys from any keyboard.
- the song comes over AVRCP (the remote-control part of Bluetooth audio, as car
  stereos use): title, artist, album, length, following track changes. Android
  always says "paused" to a non-audio device, so playing/paused is worked out
  from whether the position moves.

No app is needed on the phone or PC, and the sound stays where it is.
"Show as headphones" (☰) pairs as headphones instead (A2DP + AVRCP keys) for
devices that refuse the above; then the phone may move its sound to the Kindle.

**Tested on a Kindle Paperwhite 6 (MediaTek Bluetooth) with Android.**

## How it works

- `main.lua`: the KOReader screen (Tools › Media remote).
- `daemon/`: a small service in Python using Google Bumble (Apache-2.0), a full
  Bluetooth host stack. `remote.py` is the AVRCP controller (and optional headphones),
  `hidkeys.py` the media keys,
  `kindle.py` borrows the chip, `main.py` serves the screen on 127.0.0.1:47321.
- `runtime/`: Python 3.12 for ARM (armhf) with its own loader and libraries
  (from Ubuntu 24.04 packages), plus Bumble and cryptography. Built by
  `tools/build_runtime.sh`. About 45 MB.
- `run.sh`: starts/stops the service.

While the service runs it has the Bluetooth chip: **Amazon's Bluetooth
(audiobooks, VoiceView) is off**. "Stop Bluetooth and close" gives it back, and
the service also stops by itself if KOReader quits.

## Install

**ZenPM:** add this source in ZenPM › Sources, then install **Media remote**:

    https://helloparthshah.github.io/btmedia.koplugin/

**By hand:** download `btmedia.koplugin.zip` from the
[latest release](https://github.com/helloparthshah/btmedia.koplugin/releases/latest),
unzip it into `koreader/plugins/` (ZenFM or USB) and restart KOReader.

Open it from Tools › Media remote (or bind a gesture). The first time: ☰ › Pair
a device, then choose **Kindle Remote** in your phone's or PC's Bluetooth settings.

## First run, step by step

1. **Recovery first.** If Bluetooth gets into a bad state the Kindle could get
   stuck; have USB SSH ready (Jobman on firmware 5.16+, or usbnetlite).
2. **Demo mode (no Bluetooth).** ☰ › Demo mode: off → it turns on and plays a
   pretend phone. Checks that the bundled Python runs on your Kindle. Expect
   "Connected to Demo phone" with *Clair de lune* within ~10 s.
3. **Bluetooth.** ☰ › Demo mode: on → off. The screen says "Waiting for your
   phone or PC". ☰ › Pair a device, then on the phone/PC open Bluetooth and
   choose **Kindle Remote**. Play something: the track should appear.
4. Try play/pause, next, previous, volume, and changing tracks on the phone.
5. ☰ › Stop Bluetooth and close, then check the Kindle's own Bluetooth works.

## If something goes wrong

Logs are in `btmedia.koplugin/data/`: `service.log` (the service) and
`stdout.log` (Python's own errors).

By SSH:

    sh /mnt/us/koreader/plugins/btmedia.koplugin/run.sh stop
    initctl start btmanagerd; initctl start acsbtfd    # Amazon's Bluetooth back

## Status

- Works: Paperwhite 6 with Android (song info, buttons, sound stays on the phone).
- Not yet tried: Windows, macOS, Linux, other Kindles.

## Development

    tools/build_runtime.sh <work-dir> .     # ARM runtime (Ubuntu 24.04 host, armhf sources)
    python tests/test_remote.py             # Bluetooth logic vs an emulated phone (Bumble)
    python tests/run_lua.py tests/test_ui.lua   # the screen vs the service in demo mode

Releases: push a tag like `v1.0.0` (or run the Release workflow). CI builds the
runtime, publishes the zip and updates the ZenPM source in `zenpm/`.

The runtime (~45 MB) isn't in git: build it, or take it from a release zip.

## Bundled software

The release zip bundles Python 3.12 and its libraries from Ubuntu 24.04
(armhf; PSF, glibc LGPL, OpenSSL Apache-2.0 and others: see each Ubuntu
package's copyright file), Google Bumble (Apache-2.0), cryptography
(Apache-2.0/BSD), cffi and pycparser (MIT/BSD), pyee (MIT),
typing_extensions (PSF) and platformdirs (MIT).
