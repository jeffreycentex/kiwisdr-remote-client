# KiwiSDR Remote control API (v1)

The API is a small HTTP/JSON interface for schedulers and scripts, such as [FLDigi Net Scheduler](https://github.com/jeffreycentex/fldigi-net-scheduler). With it, a program can:

- connect to a KiwiSDR, with or without a password, and disconnect
- set the frequency, mode and passband
- start and stop WAV recordings
- start, stop, and configure the built-in digital-mode decoder (and capture decoded text logs)
- configure and clear FLAMP reception
- adjust receive DSP filters and mute speaker playback without interrupting recording or decoding
- capture bounded WAV audio clips or stream live WAV audio over HTTP

The GUI shows every change the API makes, and API calls see every change made in the GUI. Both drive the same service.

rigctld (port 4532) still handles frequency and mode for WSJT-X and fldigi. The API adds what rigctl can't do: choosing a server and password, recording, and session handling.

## Enabling it

There are two ways to run the API:

- **GUI:** in the *Remote control API and session limits* box, tick **API on 127.0.0.1, port** (default port 7373). You can optionally set a token.
- **Headless:** run `python run_kiwiremote.py --headless`. The API is always on in this mode. See [Headless mode](#headless-mode).

The base URL is `http://127.0.0.1:7373/api/v1`.

## Conventions

- Request and response bodies are JSON. **POST requests must send `Content-Type: application/json`**, even with an empty body (`{}`).
- Every response has `"ok": true` or `"ok": false`. Errors also carry `{"error": {"code": "...", "message": "..."}}`. The `code` values are stable and safe to branch on; the `message` is for people to read.
- Frequencies are in Hz (`freq_hz`). `/tune` also accepts `freq_khz`.
- Numbers must be finite; `NaN` and infinity are rejected before changing application state.
- Times are in seconds. Session-policy values are in minutes, where `0` means off.
- An incompatible future version would be added as `/api/v2` next to `/api/v1`. New fields may appear in v1 responses, so clients should ignore keys they don't know.

| HTTP | `error.code` | When |
|---|---|---|
| 400 | `bad_request`, `bad_json` | missing or invalid parameter, or malformed JSON |
| 401 | `unauthorized` | a token is configured, and the request's token is missing or wrong |
| 403 | `forbidden_host` | the `Host` header isn't `localhost`, `127.0.0.1` or `[::1]` |
| 404 / 405 | `not_found`, `method_not_allowed` | unknown path, or wrong HTTP method |
| 408 | `timeout` | a request read exceeded its timeout |
| 409 | `conflict` | a recording is already running, or a previous receiver is still stopping |
| 413 / 415 | `too_large`, `unsupported_media_type` | the body is over 64 KB, or isn't JSON |
| 500 | `io_error`, `internal_error` | the file can't be written, or an unexpected error |
| 502 / 503 / 504 | `connect_failed`, `busy`, `timeout` | outcomes of `/connect` when called with `wait` |

## Endpoints

### `GET /api/v1`
Returns API information: `api` (`"kiwisdr-remote"`), `api_version` (`1`),
`app_version`, `endpoints`, `capabilities` (`connect`, `tune`, `record`,
`data`, `flamp`, `dsp`, `audio`, `audio_clip`, `audio_stream`, `tx`), and
`data_modes` (the canonical digital mode tokens supported by this client).

Clients shared across KiwiSDR Remote, Icom Remote, and other compatible
receivers should inspect `endpoints` or `capabilities` rather than hardcoding
app names.

### `GET /api/v1/status`
```json
{
  "ok": true,
  "app_version": "2.1",
  "state": "connected",
  "connected": true,
  "server": "kiwi.example.net:8073",
  "last_error": null,
  "tune": {"freq_hz": 7110000, "mode": "LSB", "passband": 2800},
  "s_meter_dbm": -84.2,
  "s_meter": "S7",
  "session": {
    "server": "kiwi.example.net:8073", "password": true, "tls": false, "local": false,
    "limit_s": 7200, "remaining_s": 5321, "connected_for_s": 1879,
    "reset_interval_s": 7200, "next_reset_s": 5321,
    "resets": 0, "reconnects": 0, "ended": null
  },
  "recording": {
    "active": true, "path": "/home/me/Music/KiwiSDR/20261026_net.wav",
    "seconds": 1820.4, "gap_seconds": 0.0, "waiting_for_audio": false,
    "max_seconds": 3600, "remaining_s": 1779
  },
  "audio_output": true,
  "audio": {"output": true, "muted": false},
  "data": {
    "active": true, "state": "receiving", "mode": "CONTESTIA-4-250",
    "sweetspot_hz": 1500.0, "squelch": true, "threshold": 20,
    "quality": 64, "log_path": null
  },
  "flamp": {
    "directory": "/home/me/Documents/KiwiSDR/Received",
    "auto_save": true,
    "transfers": []
  }
}
```

`audio_output` is true when either desktop audio output is active. Output device selection remains a desktop control.

`state` is one of:

| `state` | Meaning |
|---|---|
| `idle` | not connected |
| `connecting` | first connection attempt in progress |
| `connected` | audio is flowing |
| `reconnecting` | the link dropped, retrying every 5 s |
| `busy` | all of the server's channels are taken, retrying every 15 s |
| `failed` | gave up; `last_error` says why (bad password, server down, redirect loop) |

`session` is `null` before the first connect. For a TLS connection, `server` (top level and in `session`) is written `https://host:port`, and `session.tls` is `true`.

### `POST /api/v1/connect`
| Field | Type | Default | |
|---|---|---|---|
| `server` | string | **required** | `host`, `host:port` or a URL; the port defaults to 8073 (443 with TLS). An `https://` or `wss://` URL turns `tls` on |
| `password` | string | `""` | the Kiwi's user password, or its time-limit-exemption password |
| `user` | string | `"kiwiremote"` | name shown in the Kiwi's user list |
| `wait` | number | `0` | seconds (at most 60) to wait for a definite answer |
| `session_limit_min` | number | from policy | override for this session; `0` = no limit |
| `reset_interval_min` | number | from policy | override for this session; `0` = no reset |
| `compression` | bool | from GUI/CLI | request ADPCM-compressed audio |
| `tls` | bool | `false` | connect over TLS, for Kiwis served over https. The certificate must be trusted (system store, or certifi's bundle when installed); an untrusted certificate fails the connect with `connect_failed` |

If a connection already exists, it is replaced. A running recording continues across the switch, and if the new server's sample rate differs, a new file part (`_1.wav`) is started.

- **Without `wait`**, the call returns `202 Accepted` immediately, and the app keeps trying in the background.
- **With `wait`**, the call returns one of:
  - `200`: connected
  - `503 busy`: all channels taken; the app keeps retrying
  - `502 connect_failed`: bad password, server down, or a TLS failure (untrusted certificate, or TLS asked of a server without it); the app has stopped trying
  - `504 timeout`: no answer yet; the app is still trying

### `POST /api/v1/disconnect`
Disconnects and ends the session. **A running recording is closed as well.** The response includes `recording_stopped`, which holds the closed recording's info, or `null` if nothing was recording.

### `POST /api/v1/tune`
Any combination of `freq_hz` or `freq_khz` (number), `mode` (`USB`, `LSB`, `AM`, `AMN`, `AMW`, or `FMN`) and `passband` in Hz. Omit `passband` or use `0` to select the default when changing modes. The aliases `PKTUSB`, `PKTLSB`, `PKTAM`, `PKTFM`, `USB-D`, `LSB-D`, `AM-D`, `FM-D`, `SAM`, and `FM` are also accepted. Tuning works with or without a connection. The setting is applied on connect. Returns `{"tune": {...}}`.

### `POST /api/v1/record/start`
| Field | Type | |
|---|---|---|
| `path` | string | full file path. It must end in `.wav`, or have no extension, in which case `.wav` is added |
| `dir` | string | folder; the default is the GUI's recording folder or `--record-dir` |
| `name` | string | file name template, used when `path` isn't given. Fields: `{date}` (YYYYMMDD, UTC), `{time}` (HHMMSSZ), `{freq_khz}`, `{mode}`, `{server}`. Default `kiwi_{date}T{time}_{freq_khz}kHz_{mode}` |
| `max_seconds` | number | stop automatically after this much wall-clock time. Recommended, so a recording ends even if the scheduler never sends stop |

How file names are handled:
- Existing files are never overwritten: `_1`, `_2`, … is appended instead.
- Characters other than letters, digits and `._+-` in a name are replaced with `_`.
- The response gives the actual path.

When no Kiwi is connected, recording waits for audio. If audio stops mid-recording (a periodic reset or a reconnect), **silence is inserted for the gap** when audio returns, so a position in the file still matches the clock time. `gap_seconds` reports how much silence was inserted.

The API only records WAV (16-bit mono at the Kiwi's native ~12 kHz rate). The GUI can also record M4A.

### `POST /api/v1/record/stop`
Returns `{"was_recording": bool, "recording": {"active": false, "path", "seconds", "gap_seconds", "reason"}}`. If nothing was recording, `was_recording` is `false` and the call still returns `ok`, so it is safe to call unconditionally.

## Standardized Digital Mode Names

Across KiwiSDR Remote, Icom Remote, and other compatible clients, digital
modes use **canonical uppercase hyphen-separated tokens** with no spaces or
slashes:

| API token | Modem | Occupied width |
|---|---|---|
| `AUTO` | Auto (RSID detection) | varies |
| `MFSK16` | MFSK-16 | 250 Hz |
| `MFSK32` | MFSK-32 | 500 Hz |
| `MFSK64` | MFSK-64 | 1000 Hz |
| `CONTESTIA-4-250` | Contestia 4/250 | 250 Hz |

- Requests match case-insensitively (`mode.strip().upper()`) against this
  exact set; unknown names return `400 bad_request`.
- Responses always return the canonical uppercase token.

### `POST /api/v1/data/start`
Start (or switch) the built-in digital-mode decoder in a single call.

| Field | Type | Default | Meaning |
|---|---|---|---|
| `mode` | string | *(required)* | Canonical digital mode token (`AUTO`, `MFSK16`, `MFSK32`, `MFSK64`, `CONTESTIA-4-250`) |
| `sweetspot_hz` | number | `1500` | Audio center frequency in Hz (must keep the mode's occupied width inside 0–3000 Hz) |
| `squelch` | boolean | `true` | Enable modem squelch |
| `threshold` | integer | `20` | Squelch threshold (`0`–`100`) |
| `log_path` | string | `null` | Optional `.txt` path to save decoded RX text (exclusive creation; never overwrites) |
| `log_dir` | string | `null` | Folder for a templated `.txt` transcript when `log_path` isn't given |
| `log_name` | string | `null` | Filename template for the `.txt` transcript (same placeholders as `/record/start`) |

Returns `{"ok": true, "data": {...}}` matching the `data` object in `/status`.
If decoding is already active, it cleanly restarts with the new mode and
sweetspot.

### `POST /api/v1/data/stop`
Stop digital decoding and close any active transcript file.
Returns `{"ok": true, "was_active": bool, "data": {...}}`. Safe to call when
decoding is already stopped.

### `POST /api/v1/data/squelch`
Adjust modem squelch live without restarting the decoder.
Give `squelch` (boolean) and/or `threshold` (integer `0`–`100`).
Returns `{"ok": true, "data": {...}}`.

### `GET /api/v1/data/text`
Poll recent decoded text from a bounded in-memory ring (up to 64 KB).
Optional query parameter `?since=<seq>` returns only text decoded after
character offset `seq`:

```json
{"ok": true, "seq": 142, "text": "DE NCS CHECK-IN\n", "truncated": false}
```

### `POST /api/v1/flamp/configure`
Configure FLAMP reception (e.g., to route auto-saved files into a per-net
folder before a net starts). Give `dir` (string) and/or `auto_save` (boolean).
Returns `{"ok": true, "flamp": {"directory", "auto_save", "transfers"}}`.

### `POST /api/v1/flamp/clear`
Clear FLAMP transfer state. Pass `{"id": "63EF"}` to clear one transfer, or
`{}` to clear all transfers. Returns `{"ok": true, "flamp": {...}}`.

### `POST /api/v1/dsp`
Configure receive DSP filters (any subset of fields):

| Field | Type | Scope |
|---|---|---|
| `bandpass_enabled` | boolean | Computer custom bandpass filter (requires SciPy) |
| `bandpass_center` | number | Bandpass center frequency (Hz) |
| `bandpass_width` | number | Bandpass width (Hz) |
| `notch_enabled` | boolean | Computer manual audio notch (requires SciPy) |
| `notch_center` | number | Audio notch center frequency (Hz) |
| `notch_width` | number | Audio notch width (Hz) |
| `nr` | boolean | KiwiSDR Noise Reduction (WDSP) |
| `auto_notch` | boolean | KiwiSDR Auto Notch (WDSP) |
| `nb` | boolean | KiwiSDR Noise Blanker |
| `nb_gate_us` | integer | KiwiSDR Noise Blanker gate time (`100`–`5000` µs) |
| `nb_threshold` | integer | KiwiSDR Noise Blanker threshold (`0`–`100` %) |

Returns `{"ok": true, "dsp": {...}}`.

### `POST /api/v1/audio`
Mute or unmute local speaker/monitor playback without affecting WAV
recording, Data decoding, FLAMP reception, or audio clips/streams:

```json
{"mute": true}
```

Returns `{"ok": true, "audio": {"output": true, "muted": true}}`.

### `GET /api/v1/audio/clip`
Capture a bounded mono 16-bit PCM **`audio/wav`** clip directly over HTTP
(ideal for AI/speech transcription, signal diagnosis, or quick snapshots).

| Query param | Default | Meaning |
|---|---|---|
| `seconds` | `10` | Duration in seconds (`0.5`–`60`) |
| `source` | `recent` | `recent` returns up to the last `seconds` from a 60 s in-memory ring buffer immediately; `live` records the next `seconds` |
| `raw` | `false` | `true` = pre-DSP audio (for digital tone/RSID analysis); `false` = post-DSP audio |
| `rate` | `48000` | Sample rate in Hz: `8000`, `16000`, `24000`, or `48000` |

### `GET /api/v1/audio/stream`
Live continuous mono 16-bit PCM **`audio/wav`** stream (44-byte streaming
WAV header followed by real-time PCM chunks). Supports `?raw=true|false` and
`?rate=8000|16000|24000|48000`. Up to 4 concurrent listeners are allowed;
slow clients drop frames rather than stalling radio audio.

```bash
# Grab the last 15 seconds at 16 kHz for speech/AI analysis:
curl -s 'http://127.0.0.1:7373/api/v1/audio/clip?seconds=15&rate=16000' -o recent.wav

# Listen or pipe the live stream:
ffplay -nodisp 'http://127.0.0.1:7373/api/v1/audio/stream'
```

## Session policy

The policy is configured in the GUI box, or with headless flags. Overrides are per connect call.

| Rule | Default | |
|---|---|---|
| Limit with a password | none | the session keeps going, reconnecting at every periodic reset |
| Limit without a password | 45 min | total connected time; then the recording is closed and the app disconnects |
| Periodic reset | every 120 min | disconnect, wait 15 s (`reset_pause_s`), reconnect. The recording continues. A limit, if set, keeps counting across resets |
| Local exemption | on | Kiwis reached over loopback, private (10/8, 172.16/12, 192.168/16, fc00::/7) or link-local addresses get no limit and no reset |

- Locality is judged by the address actually connected to, not the name typed in. A LAN Kiwi reached through a public DNS name and your router's port forward counts as remote.
- `session_limit_min` and `reset_interval_min` passed to `/connect` override the policy, including for local Kiwis.
- With the defaults, a passworded session to a remote Kiwi runs until you disconnect, with a 15 s reconnect every 2 hours. A session without a password stops after 45 min.

## Security

The API is designed to be reachable only from this computer:

- It binds to `127.0.0.1`. In headless mode, binding to any other address (`--api-host`) is refused unless a token is set.
- With a token configured, every request needs `Authorization: Bearer <token>` (or `X-Api-Token: <token>`).
- POST requests must be `application/json`. A web page can't send that to another site without a CORS preflight, and the API never approves one, so a page in your browser can't drive the app.
- The `Host` header must be a loopback name. This blocks DNS-rebinding attacks.
- Kiwi passwords are never logged and never returned by `/status`, which only reports `"password": true/false`.

## Command-line client

```bash
python run_kiwiremote.py ctl status
python run_kiwiremote.py ctl connect kiwi.example.net:8073 --password secret --wait 10
python run_kiwiremote.py ctl tune --khz 7110 --mode LSB
python run_kiwiremote.py ctl record-start --name "{date}_texas_net" --max-seconds 5400
python run_kiwiremote.py ctl record-stop
python run_kiwiremote.py ctl data-start --mode CONTESTIA-4-250 --sweetspot 1500 --log-name "{date}_texas_net"
python run_kiwiremote.py ctl data-squelch --on --threshold 15
python run_kiwiremote.py ctl data-text --since 0
python run_kiwiremote.py ctl data-stop
python run_kiwiremote.py ctl flamp-configure --dir ~/Nets/TexasNet --auto-save
python run_kiwiremote.py ctl flamp-clear
python run_kiwiremote.py ctl audio --mute
python run_kiwiremote.py ctl audio-clip --seconds 15 --rate 16000 --out recent.wav
python run_kiwiremote.py ctl disconnect
```

The client takes `--host`, `--port` and `--token`; the token can also come from `$KIWIREMOTE_API_TOKEN`. It prints the JSON response and exits with `0` (ok), `1` (the API reported an error) or `2` (the app couldn't be reached). Frozen builds include the same client as `kiwiremote-cli ctl …`.

## Using it from Python

`kiwiremote/ctl.py` contains `ApiClient`, which depends only on the standard library and can be copied into another project:

```python
from kiwiremote.ctl import ApiClient

kiwi = ApiClient()                                  # 127.0.0.1:7373, token=None
code, r = kiwi.connect("kiwi.example.net:8073", password="pw", wait=15)
if not r["ok"]:
    raise RuntimeError(r["error"]["message"])
kiwi.tune(freq_khz=7110, mode="LSB")                 # skip if fldigi tunes via rigctld
code, r = kiwi.record_start(name="{date}_texas_net", max_seconds=90 * 60)
print("recording to", r["recording"]["path"])
# ... at the end of the net:
kiwi.record_stop()
kiwi.disconnect()
```

Equivalent `curl` commands:

```bash
curl -s localhost:7373/api/v1/status
curl -s -X POST -H 'Content-Type: application/json' \
     -d '{"server":"kiwi.example.net:8073","password":"pw","wait":15}' localhost:7373/api/v1/connect
```

## Headless mode

```bash
python run_kiwiremote.py --headless --record-dir ~/net-recordings
python run_kiwiremote.py --headless --help        # all options
```

Headless mode runs the API, rigctld and recording without a window and without Qt. It suits machines with no desktop session or no sound card. Useful options:

- `--api-port`, `--api-token`
- `--rigctl-port` or `--no-rigctl`
- `--audio-device TEXT`: also play to an output device whose name contains `TEXT`
- `--connect HOST[:PORT] --password …`: connect at startup; add `--tls`, or write `https://HOST[:PORT]`, for a Kiwi served over https
- the policy flags: `--limit-password-min`, `--limit-public-min`, `--reset-interval-min`, `--reset-pause-s`, `--no-local-exempt`

Ctrl+C or SIGTERM (Ctrl+Break on Windows) shuts down cleanly and finalizes the WAV file. Killing the process with `kill -9` or Task Manager leaves the WAV header without its final length.

## Local build behavior

GUI, HTTP and rigctld tuning/recording commands share one bounded service command
queue. Waiting for a connection does not block disconnect or session timers.
Concurrent recording starts have one winner; the other requests return `conflict`.

Recordings reserve every filename exclusively, including parts created after a
sample-rate change. WAV files rotate at 1 GiB of PCM data. Recording storage runs
on a separate writer with at most 256 pending operations and 4 MiB of queued audio;
overflow stops recording with an error instead of silently dropping samples.
Stopping recording drains queued audio and finalizes the file before replying.
Recording names accept simple `{date}`, `{time}`, `{freq_khz}`, `{mode}` and
`{server}` substitutions, with no format specifications or attribute/index access.

TLS connections reject redirects to plaintext. Passwords are not forwarded when
redirects change the hostname or port: connect explicitly to the destination if
you trust it. Public receivers without passwords may still redirect across hosts.

Both control listeners accept up to 32 simultaneous clients. HTTP reads time out
after 10 seconds; rigctld idle reads time out after 120 seconds and command lines
are limited to 4096 bytes. HTTP rejects negative/duplicate lengths, bodies over
64 KiB and transfer encodings. WebSocket frames/messages are limited to 1 MiB and
1024 fragments. These limits also apply when using a token.

The HTTP API remains plaintext and rigctld has no authentication. Keep listeners
on loopback, or put remote access behind an authenticated encrypted tunnel.
