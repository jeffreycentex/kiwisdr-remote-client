# Changelog

## 2.1 — 2026-12-28

- Expanded the `/api/v1` HTTP API (compatible with Icom Remote Next v2.1 while preserving KiwiSDR `/connect`, `/disconnect`, and session-policy endpoints):
  - Added `capabilities` and `data_modes` to `GET /api/v1`, and `s_meter`, `audio`, `data`, and `flamp` to `GET /api/v1/status`.
  - Added digital decoder control endpoints: `POST /api/v1/data/start` (with canonical mode tokens and optional exclusive `.txt` transcript logging), `POST /api/v1/data/stop`, `POST /api/v1/data/squelch`, and `GET /api/v1/data/text?since=<seq>`.
  - Added FLAMP control endpoints: `POST /api/v1/flamp/configure` and `POST /api/v1/flamp/clear`.
  - Added `POST /api/v1/dsp` for local Audio Bandpass/Notch and KiwiSDR Noise Reduction, Auto Notch, and Noise Blanker settings.
  - Added `POST /api/v1/audio` (`mute`) to silence local playback without interrupting recordings, decoding, or HTTP audio taps.
  - Added `GET /api/v1/audio/clip` (bounded recent/live mono 16-bit WAV capture) and `GET /api/v1/audio/stream` (live streaming WAV audio, up to 4 concurrent clients).
- Added corresponding `ctl` CLI subcommands and `ApiClient` methods, synced API updates to the GUI, and accepted cross-client mode aliases (`USB-D`, `LSB-D`, `AM-D`, `FM-D`, `PKTFM`, `FM`).

## 2.0.3 — 2026-12-27

- Fixed Contestia 4-250 dropping linebreaks in the Data tab. Contestia's 6-bit alphabet emits CR (`\r`) rather than LF (`\n`), which the embedded fldigi-core text filter discarded; the native decoder wrapper now translates bare CR to LF for display while collapsing CRLF pairs and leaving raw octets untouched.

## 2.0.2 — 2026-12-20

- Moved Theme selection and Exit into the menu bar (`File → Exit`, `Theme → …`) to give the Listen waterfall more vertical space.
- Added a `Presets` menu with an in-app **Edit presets…** table dialog (Name, Freq in kHz, and optional Mode), plus **Import presets…** and **Export presets…**, and raised the preset limit to 20 buttons.
- Replaced the plain connection-state label with a colorblind-safe status pill (`IDLE`, `CONNECTED`, `CONNECTING…`, `RECONNECTING…`, `BUSY`, `FAILED`).
- Removed the duplicate connection prompt next to the S-meter so the **Signal** meter spans the full width.
- Upgraded Tuning controls to match Icom Remote Next: larger `−` / `+` step buttons flanking the frequency readout, and checkable mode push buttons with a bold 2 px accent border.
- Aligned the Waterfall toolbar buttons (`−`, `+`, `Band`, speed, and `Auto levels`) with uniform height and padding, and applied Icom Remote Next's colorblind-safe button, tab, and progress-bar contrast rules across all themes.

## 2.0.1 — 2026-12-19

- Sent `User-Agent: kiwiclient` with every connection to a receiver, including redirect hops. The KiwiSDR proxy blocks connections without it and bans the address they came from. kiwiclient is updated to 1.12 (commit 0ceb35e), which also brings its GPL license and copyright files.

## 2.0 — 2026-12-13

2.0 brings the digital-mode receive work (the 0.1–0.3 previews below) together
with the 1.x desktop app, and adds a waterfall.

- Added a waterfall at the bottom of the Listen tab: click to tune, wheel or −/+ to zoom, drag to pan, with speed and level controls. It shares the audio connection's identity on the Kiwi and keeps the tuned frequency in view.
- Linked the waterfall to the Data tab: Shift+click puts a signal on the decoder's sweetspot, and a green band marks where the decoder is listening.
- Narrow signals such as FT8 and CW stay visible when the Kiwi sends more points than the window is wide.
- The waterfall pauses (the Kiwi stops sending lines) when switched off, on another tab or minimised, without closing its connection, because a Kiwi drops the audio connection along with its waterfall.
- Added colour themes matching Icom Remote Next. The app now follows the system's light or dark appearance by default; Light, Dark and named schemes are in the Theme selector.
- Added an Exit button and File → Exit.
- The default window is 680 × 680. Quick Tune moved into the Tuning box and the S-meter beside the connection status, so Listen fits a row of Quick Tune buttons and the waterfall without scrolling. Session limits moved to the status bar. Saved window sizes reset once to the new default.
- Hardened input validation, recording shutdown on errors, periodic-reset retries, audio-device queries and IPv6 API hosts.

## 0.3 — 2026-11-15

- Added simultaneous playback to two audio devices, such as speakers and BlackHole 2ch, with independent gain controls and saved device selections.
- Kept each output's buffering and clock correction independent; stopping or losing one output leaves the other running.

## 0.2 — 2026-11-12

- Fixed password encoding and sent the entered password for both receiver access and daily IP time-limit exemption.
- Stopped rejected time-limit connections with a clear error before sending receiver setup commands.

## 0.1 — digital modes preview

- Added embedded MFSK16, MFSK32, MFSK64, and Contestia 4-250 decoding on the Data tab.
- Added live decoder squelch, a quality meter, and RSID Auto mode for the four supported modes.
- Added audio-file decoding alongside receiver audio.
- Added FLAMP file assembly and saving, including CRC validation, missing-block tracking, repeated transmissions, binary encodings, and LZMA decompression.
- Included the pinned GPL decoder source, license notices, native build tooling, and automated known-text tests.

## 1.1

- Added AMN, AMW, and FMN tuning modes.
- Added up to 15 named Quick Tune buttons from `quicktune.txt`. The buttons update when the file is saved and disappear when it is deleted.
- Added a DSP tab with a KiwiSDR Noise Blanker, Auto Notch, and Noise Reduction, plus local Audio Bandpass and Manual Notch filters.
- Added a Log tab with plain-text export and moved Record to file to the Audio tab.
- Fixed the macOS app bundle so it appears in the Dock and can receive keyboard input.

## 1.01

- Added a radio waveform icon to the Windows GUI executable and macOS app bundle.

## 1.0

- Packaged the Windows and Linux GUI and command-line tools as standalone executables with their dependencies bundled inside.
