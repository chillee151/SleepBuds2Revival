# SleepBuds2Revival

Reverse-engineered BLE tools for Bose Sleepbuds II. The repo includes a Python CLI, a Flask web UI, protocol reference notes, audio conversion helpers, and high-level controller code for scanning, reading status, controlling playback, phone-free mode, and uploading converted audio.

## Current Capabilities

- Scan for nearby Sleepbuds
- Cache discovered left/right bud addresses
- Read battery, firmware, serial number, playback state, sound IDs, and GATT services
- Play or stop a built-in sound on one bud or both buds
- Set volume
- Enable or disable phone-free mode
- Convert audio into the Sleepbuds transfer format
- Upload `.bin` audio files through the reverse-engineered TUMBLE transfer flow
- Run a local web UI for common controls

The protocol findings are documented in `PROTOCOL_REFERENCE.md`.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

For audio conversion, install `ffmpeg` if it is not already available on your machine.

## CLI Usage

Scan first so the repo can cache the BLE addresses:

```bash
python3 cli.py scan
```

Then inspect and control the buds:

```bash
python3 cli.py status
python3 cli.py sounds
python3 cli.py play 31567 --both
python3 cli.py volume 50 --both
python3 cli.py stop --both
python3 cli.py phone-free --both
python3 cli.py phone-free-off --both
python3 cli.py services
```

Audio helpers:

```bash
python3 cli.py convert path/to/audio.wav
python3 cli.py upload path/to/audio.bin
```

## Web UI

```bash
python3 app.py
```

The Flask app opens a browser at `http://localhost:5000` and uses the same cached address files as the CLI.

## Repo Layout

- `cli.py`: command-line interface
- `app.py`: Flask web controller
- `sleepbuds/controller.py`: high-level BLE controller
- `sleepbuds/scanner.py`: discovery and status reads
- `sleepbuds/protocol.py`: UUIDs, constants, sound maps, and byte layouts
- `sleepbuds/audio.py`: audio conversion helpers
- `sleepbuds/tumble.py`: file transfer implementation
- `templates/index.html`: web UI
- `PROTOCOL_REFERENCE.md`: reverse-engineered BLE notes

## Notes

- BLE access requires the buds to be out of the case, powered, and not already connected to another device.
- macOS Bluetooth behavior can be finicky; rerun `scan` if cached addresses stop working.
- The left and right buds require different BLE write behavior in some cases. The controller tries the safer/fallback paths documented in the protocol reference.
