# KiwiSDR Remote Client

KiwiSDR Remote Client is an open-source, receive-only application for Windows,
macOS, and Linux. It connects to a KiwiSDR on your local network or over the
internet using the receiver protocol implemented by the KiwiSDR team's
[kiwiclient](https://github.com/jks-prv/kiwiclient).

Listen through your speakers, send audio over a virtual audio cable to programs
like fldigi or WSJT-X, or do both at once. The client can also record audio,
provide rig control, apply additional filters, decode supported fldigi digital
modes, and reassemble FLAMP messages and files.

The project builds on [KiwiSDR Remote](https://github.com/jeffreycentex/kiwisdr-remote)
and bundles a pinned copy of kiwiclient. See the [changelog](CHANGELOG.md) for
release details.

Find public receivers on the [KiwiSDR worldwide map](http://map.kiwisdr.com/)
or in the [KiwiSDR receiver list](http://rx.kiwisdr.com/).

## What it does

- **Tune:** USB, LSB, AM, AMN, AMW and FMN, with adjustable bandwidth and receiver-specific frequency limits.
- **Listen:** play the same audio through up to two devices at once, with separate gain and clock correction for each.
- **See the band:** a waterfall at the bottom of **Listen**: click to tune, wheel or −/+ to zoom, drag to pan, and Shift+click to put a signal on the Data decoder's sweetspot.
- **Record:** native-rate mono WAV, or AAC in M4A/MP4 when PyAV is installed.
- **Control:** hamlib NET rigctl on `127.0.0.1:4532`, plus an HTTP/JSON API on `127.0.0.1:7373` for connecting, tuning, recording, controlling the digital decoder and FLAMP, adjusting DSP filters, muting speaker playback, and capturing or streaming WAV audio.
- **Filter:** use the KiwiSDR noise blanker, auto notch, and noise reduction, plus a local bandpass and manual notch.
- **Run headless:** connect, tune and record without loading Qt.
- **Decode digital text:** MFSK16, MFSK32, MFSK64, and Contestia 4-250 directly from the receiver audio on the Data tab.
- **Receive FLAMP:** track missing blocks across repeated transmissions and save completed files on the FLAMP tab.
- **Use a compact desktop:** a 680 × 680 window with Listen, Audio, DSP, Automation, Data, FLAMP and Log tabs. It follows the system's light or dark appearance; the **Theme** menu offers System, Light, Dark and named schemes (the same set as Icom Remote Next). Smaller windows scroll, and window geometry is saved.

The GUI, API and hamlib tuning share one service command queue. Recording has a
separate bounded writer, exclusive file creation, and WAV rotation at 1 GiB.
Existing recordings are never intentionally replaced, including numbered parts.

## Install and run

Requires Python 3.10 or newer. Install dependencies in a virtual environment:

```bash
git clone https://github.com/jeffreycentex/kiwisdr-remote-client.git
cd kiwisdr-remote-client
python -m venv .venv
# macOS / Linux
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python build_decoder.py
python run_kiwiremote.py
```

Linux also needs PortAudio (`sudo apt install libportaudio2` on Debian/Ubuntu)
and the usual Qt runtime libraries. `samplerate` provides higher-quality
resampling and is skipped on Windows; linear interpolation is the fallback.
PyAV supplies M4A/MP4 recording. WAV works without it. SciPy supplies the local
Audio Bandpass and Manual Notch filters. `certifi` supplements the
system TLS trust store.

Source installations need a C compiler and a C++17 compiler to build the bundled
digital decoder. On macOS use the Xcode command line tools, on Linux use GCC,
and on Windows use MinGW-w64 through MSYS2. For Windows run
`python build_decoder.py --cc gcc --cxx g++` in the UCRT64 environment.
The packaged application includes the decoder.

The Python package and launchers retain their original names (`kiwiremote`,
`run_kiwiremote.py`, and `kiwiremote-cli`) for compatibility. The desktop app is
still named **KiwiSDR Remote**.

## Desktop quick start

1. Enter `host:port`, or `https://host[:port]` for a TLS receiver. Supply a receiver password only if needed, then choose **Connect**. The password is sent for both receiver access and Kiwi’s daily IP time-limit exemption; an exemption requires a match with the password configured by the receiver owner.
2. Set frequency in kHz, mode and bandwidth on **Listen**.
3. Choose one or two output devices on **Audio**. Enable **Play to** and optionally **Also play to** to send the same audio to both, for example Mac speakers and BlackHole 2ch. Each output has its own gain control and remembers its selection. See [virtual audio setup](docs/VIRTUAL_AUDIO.md).
4. In **Audio → Record to file**, select a format and folder, then choose **Record**. **Open** reveals the output folder.
5. Use **Automation** to configure rigctld, the API and session limits.
6. Use **DSP** to enable the KiwiSDR noise blanker and set its gate time and threshold.
7. Use **Log → Export log…** to save the latest 2,000 lines of the session log as plain text.
8. Choose **File → Exit** to disconnect, save settings and close.

### Waterfall

Once audio is connected, the **Waterfall** box on **Listen** opens a second
stream (`W/F`) to the same receiver, using the audio socket's URL timestamp so
the Kiwi treats both as one user. It starts on the whole band around the tuned
frequency (for example all of 40 m) and keeps the tuned frequency in view as you
retune. The yellow line and shading mark the tuned frequency and passband.

- **Click** to tune there, snapped to the tuning step.
- **Shift+click** (USB or LSB) retunes so that signal lands on the **Data** tab's sweetspot, ready to decode. While decoding, a green band marks the frequencies the decoder is listening to.
- **Wheel** zooms around the pointer; **−** / **+** zoom around the tuned frequency; **Band** returns to the band view.
- **Drag** sideways to pan. With the waterfall focused, **+**/**−**, **Left**/**Right** and **Home** do the same.
- **Speed** uses the Kiwi's own steps: 1 Hz, Slow, Medium and Fast (about 1, 5, 13 and 23 lines a second). **Levels** sets the colour range automatically from the noise floor, or to a fixed floor and ceiling in dBm.

The waterfall follows the audio connection: it stops when audio disconnects
and resumes after a periodic reset or reconnect, keeping your zoom. If its
stream fails it retries every 10 s. It pauses (the Kiwi stops sending lines,
but the connection stays open) when you untick **Waterfall**, after 5 s on
another tab, or with the window minimised, and resumes when **Listen** is shown
again. It is never closed while audio plays, because a Kiwi drops the audio
connection along with its waterfall. On a busy public receiver, untick
**Waterfall** before connecting and no waterfall stream is opened. Some Kiwis
have fewer waterfall channels than audio channels, so the waterfall can stay
empty while audio plays.

When the Kiwi sends more points than the window is wide, each pixel shows the
strongest point it covers, so narrow signals such as FT8 and CW stay visible.

### Digital text reception

Tune the receiver on **Listen**, normally in USB, and set a receiver bandwidth
that includes the complete digital signal. On **Data**, select MFSK16, MFSK32,
MFSK64, or Contestia 4-250, enter the signal's audio center in **Sweetspot**, and
choose **Start decoding**. The sweetspot is measured in audio Hz. It does not
change the radio frequency. Use **Stop decoding** before changing the mode or
sweetspot.

**Squelch** starts enabled with a threshold of 20. The **Quality** meter shows
the modem's receive metric from 0 to 100, and **Open/Closed** shows whether that
metric meets the threshold. Adjust the threshold while decoding to suppress
noise characters without restarting the modem.

Choose **Auto (RSID)** to listen for mode announcements and set the modem and
audio center automatically. Auto recognizes MFSK16, MFSK32, MFSK64, and
Contestia 4-250. MFSK64 uses the extended RSID sequence. Auto needs an RSID
announcement in the incoming audio. Select a mode and sweetspot manually for
signals that have no announcement.

To decode a recording, select **Audio file**, choose a file, then start decoding.
Files run through the same squelch and Auto detector as receiver audio and finish
automatically at the end. PCM WAV files work with the minimal dependencies.
PyAV adds formats such as M4A, MP4, FLAC, Ogg, and MP3. File decoding works
without connecting a receiver, and **Stop decoding** cancels processing.

Decoded text appears continuously in the Data pane. **Clear text** clears the
display. Starting reception also works before the receiver connects, and the
decoder resets its modem state when the receiver reconnects.
Mode, sweetspot, and squelch settings are remembered, while decoding starts off.

The decoder receives the Kiwi audio before the local Audio Bandpass and Manual
Notch filters. Receiver-side Auto Notch and Noise Reduction still affect that
audio, so turn them off for data reception.

### FLAMP file reception

The **FLAMP** tab assembles file-transfer frames received through Data from
either receiver audio or a recording. Each row shows the file, received and
total blocks, missing block numbers, and save status. Frames must pass their
CRC checks before their contents are accepted.

Choose a receive folder. **Automatically save completed files** starts enabled.
On macOS the default is `~/Documents/KiwiSDR/Received`. Disable automatic saving
to review completed transfers and use **Save selected**. Existing files are
preserved by creating a numbered filename when necessary.

Incomplete transfers remain in memory while the application is open. Stopping
and restarting Data decoding keeps valid blocks. A later transmission of the
same transfer can fill gaps, and repeated blocks are ignored. Transfers are
tracked separately by their FLAMP identifier. Conflicting metadata or block
contents are reported for review. **Clear selected transfer** resets that
transfer's receive state and leaves any saved file in place.

Plain files, BASE64, BASE128, BASE256, and FLAMP's LZMA compression are supported.
File contents are saved as received. A file's embedded digital signature is
not authenticated by the receiver. Reception is limited to 32 transfers,
32 MiB per file, and 64 MiB of retained transfer data.

The bundled engine uses the GPL fldigi modem implementation and requires no
fldigi installation or virtual audio cable. Its pinned source, licenses and
build provenance are in [third_party/fldigi-core](third_party/fldigi-core/README.md).
THOR is deferred.

### Audio filters

**DSP → Audio Bandpass** uses SciPy to filter playback and recordings.
The cutoff frequencies are center minus and plus half the width. The default
center of 1,500 Hz and width of 2,400 Hz give cutoffs of 300 and 2,700 Hz.
The filter starts off and bypasses settings that put either cutoff outside the
receiver audio's usable range. The cutoff frequencies must be above zero and
below half the incoming sample rate.

**Manual Notch** removes a narrow tone at the chosen audio frequency and width.
It starts off, with a frequency of 1,000 Hz and a width of 50 Hz.
**Auto Notch** and **Noise Reduction** use the KiwiSDR's WDSP filters. Both start
off by default. Leave them off when sending audio to a digital decoder.

### Quick Tune presets

**Presets → Edit presets…** opens an editor for `quicktune.txt` in the app's
configuration folder (on macOS,
`~/Library/Preferences/KiwiSDR Remote/quicktune.txt`). You can also use
**Presets → Import presets…** and **Presets → Export presets…** to load or save
`.txt` / `.csv` files. Each line has `name, frequency in kHz[, mode]`:

```text
# Name, frequency in kHz[, mode]
40m FT8, 7074, USB
WWV, 10000, AM
```

The app shows up to 20 buttons, five to a row, under the tuning controls on
**Listen**, with labels limited to 10 characters. One row fits the default
window together with the waterfall; more rows need a taller window or scrolling.
If a mode is given, clicking the button switches both frequency and mode;
otherwise it changes only the frequency. Lines beginning with `#` are ignored.
Save the file to update the buttons while the app is running, or delete it to
hide them.

### Keyboard shortcuts

Keyboard shortcuts use Ctrl on Windows/Linux and Command on macOS:

| Shortcut | Action |
|---|---|
| Ctrl/Command+L | Focus receiver address |
| Ctrl/Command+F | Focus frequency |
| Ctrl/Command+R | Start or stop recording |
| Ctrl/Command+Return | Connect or disconnect |

## Desktop screenshots

Screenshots show the current desktop app with example receiver and transfer data.

### Listen

![Listen tab showing receiver connection, tuning, Quick Tune presets, and the waterfall over the 40 m FT8 sub-band](docs/images/main-window.png)

### Audio

![Audio tab showing speakers and BlackHole 2ch enabled, separate gains, and recording controls](docs/images/audio-tab.png)

### DSP

![DSP tab showing Noise Blanker, Audio Bandpass, Manual Notch, Auto Notch, and Noise Reduction](docs/images/dsp-tab.png)

### Automation

![Automation tab showing Hamlib rigctld, the API, and session limits](docs/images/automation-tab.png)

### Data

![Data tab showing MFSK32 decoding, the audio sweetspot, squelch, decoder quality, and decoded text](docs/images/data-tab.png)

### FLAMP

![FLAMP tab showing a file ready to save and a second transfer waiting for missing blocks](docs/images/flamp-tab.png)

## Hamlib, API and headless mode

For WSJT-X or JS8Call, choose rig **Hamlib NET rigctl** and network server
`127.0.0.1:4532`. This app is receive-only; PTT commands are accepted and ignored.
For fldigi, enable Hamlib with the same rig and address.

```bash
rigctl -m 2 -r 127.0.0.1:4532 F 7074000
rigctl -m 2 -r 127.0.0.1:4532 M USB 2800

# Start the service in one terminal (API always enabled in headless mode).
python run_kiwiremote.py --headless --record-dir ./recordings

# Control it from another terminal.
python run_kiwiremote.py ctl connect kiwi.example.net:8073 --wait 10
python run_kiwiremote.py ctl tune --khz 7074 --mode USB
python run_kiwiremote.py ctl record-start --name "{date}_net" --max-seconds 3600
python run_kiwiremote.py ctl data-start --mode CONTESTIA-4-250 --sweetspot 1500 --log-name "{date}_net"
python run_kiwiremote.py ctl data-text --since 0
python run_kiwiremote.py ctl flamp-configure --dir ./flamp --auto-save
python run_kiwiremote.py ctl audio --mute
python run_kiwiremote.py ctl audio-clip --seconds 15 --rate 16000 --out recent.wav
python run_kiwiremote.py ctl data-stop
python run_kiwiremote.py ctl record-stop
python run_kiwiremote.py ctl disconnect
```

The GUI enables the API on the Automation tab. All interfaces share tuning,
recording, digital decoder, FLAMP, DSP, and mute state. See [the API reference](docs/API.md)
for endpoints, capabilities, canonical digital mode names, audio clips/streams,
authentication, error codes, filename templates and resource limits.

## Connections, recordings and security

- Connections retry after 5 seconds, or after 15 seconds when the receiver is busy. A bad password or invalid TLS certificate stops retries.
- TLS verifies certificates. Redirects cannot downgrade TLS to plaintext or forward a password to a different hostname or port. Connect explicitly to the destination if you trust it.
- Both control services default to loopback. The HTTP API requires a token for non-loopback binding, but remains plaintext; rigctld has no authentication. Use an authenticated encrypted tunnel for remote access.
- Browser protections require JSON POST bodies and an allowed Host header; the API does not enable CORS. Request sizes, client counts and WebSocket messages are bounded.
- Recording filenames are reserved atomically. A sample-rate change creates a new part; WAV also rotates at 1 GiB of PCM data. M4A/MP4 uses mono AAC at 48 kHz and 64 kbit/s.
- WAV reconnect gaps are filled with silence, up to 30 minutes per gap. M4A/MP4 does not insert reconnect silence. Storage overload stops recording with an error rather than silently dropping queued audio.
- Receiver passwords are neither saved nor included in application status or authentication logs. An optional API token is stored in Qt settings; protect access to your user account and settings files.

Default session policy: sessions without a password end after 45 minutes;
passworded sessions have no session limit. A periodic reset disconnects for
15 seconds every 120 minutes, retaining a running recording. Local receivers
(loopback, private or link-local connected peer addresses) are exempt. Per-connect
overrides take precedence; zero disables a limit or reset. See the API reference
for exact timer behavior.

## Tests and validation

```bash
python -m pip install numpy
python -m unittest discover -s tests -v
```

The minimal suite uses a fake KiwiSDR and requires no audio hardware. Real Qt GUI
and PyAV recording tests run when those dependencies are installed; otherwise they
are skipped. Qt tests run offscreen with isolated settings. CI runs the suite on
Linux, Windows and macOS with Python 3.10 and 3.13.

Build `python build_decoder.py --test-library` to enable the additional native
known-text checks. They generate signals in memory for all four supported modes,
then decode them using the same helper bundled with the application.

This client has been validated locally on macOS with real Qt and PyAV, a standalone
app build, and live tuning/WAV recording against
`newbraunfels.proxy.kiwisdr.com:8073`. That verifies receiving and recording;
physical audio devices and decoder applications still need testing on each system.

## Build standalone apps

```bash
python -m pip install -r requirements.txt pyinstaller
python build_decoder.py
pyinstaller --noconfirm kiwiremote.spec
```

The pinned kiwiclient sources are included; downloading them again is unnecessary.
Use `python fetch_kiwiclient.py` only when intentionally refreshing that copy.
PyInstaller builds for the current OS; it does not cross-compile.

Windows and Linux builds put two self-contained executables in `dist/` and in
the release archives. **KiwiSDR Remote** opens the GUI, and **kiwiremote-cli**
runs headless mode and API commands. On Windows both filenames end in `.exe`.
On macOS, the GUI is `dist/KiwiSDR Remote.app`. Local macOS builds are
ad-hoc signed and not notarized. GitHub Actions can build Windows x64, macOS Apple
silicon and Linux x64 archives through the **Build** workflow. Publishing a `v*`
tag triggers a release; normal pushes do not create releases.

## Code layout

| Path | Purpose |
|---|---|
| `kiwiremote/gui.py` | Desktop window, settings and queued Qt events |
| `kiwiremote/themes.py` | Colour themes (palette and stylesheet) shared in style with Icom Remote Next |
| `kiwiremote/waterfall.py`, `waterfall_view.py` | Qt-free W/F stream and view model; the Qt waterfall panel |
| `kiwiremote/service.py` | Qt-free session policy and application operations |
| `kiwiremote/commands.py` | Bounded command queue with one owner thread |
| `kiwiremote/radio.py` | Kiwi transport, TLS, redirects, reconnects and audio delivery |
| `kiwiremote/sinks.py` | Playback, buffered recording, file parts and resampling integration |
| `kiwiremote/api.py`, `ctl.py`, `headless.py` | HTTP server, CLI client and headless launcher |
| `kiwiremote/rigctld.py`, `network.py` | Hamlib adapter and bounded control connections |
| `kiwiremote/state.py`, `resample.py` | Tune/server models and streaming resampling |
| `tests/` | Fake receiver and unit/integration tests |
| `AGENTS.md` | Contributor and agent guidance |

## License and attribution

Licensed under **GPL-3.0-or-later**; see [LICENSE](LICENSE). This project retains
history and attribution from [KiwiSDR Remote](https://github.com/jeffreycentex/kiwisdr-remote).
Vendored [kiwiclient](https://github.com/jks-prv/kiwiclient) sources retain their own
licenses: parts are GPL-2.0-or-later and `mod_pywebsocket` is BSD. Keep upstream
copyright and license notices when redistributing source or binaries.
