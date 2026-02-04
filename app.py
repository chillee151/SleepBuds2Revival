#!/usr/bin/env python3
"""
Bose Sleepbuds II Web GUI.

Run: python3 app.py
Opens a browser to http://localhost:5000 with full sleepbuds control.
"""

import asyncio
import logging
import struct
import threading
import webbrowser
from datetime import datetime
from pathlib import Path

from bleak import BleakClient
from flask import Flask, jsonify, render_template, request

from sleepbuds.controller import SleepbudsController
from sleepbuds.protocol import (
    ALL_SOUNDS,
    AUDIO_FRAME_SIZE,
    AudioOffset,
    DEFAULT_TRACK_ID,
    FILE_ID_TO_NAME,
    FILE_ID_TO_TRACK_ID,
    SOUNDS_DROWSY,
    SOUNDS_KINGSLEY,
    Characteristic,
)
from sleepbuds.scanner import connect_and_read, scan_for_sleepbuds

logger = logging.getLogger("sleepbuds.web")

app = Flask(__name__)

# Address files (same as CLI)
_address_file = Path(__file__).parent / ".sleepbuds_address"
_addresses_file = Path(__file__).parent / ".sleepbuds_addresses"


# =============================================================================
# BLE Manager - bridges Flask (sync) with bleak (async)
# =============================================================================

class BLEManager:
    """Manages an asyncio event loop in a daemon thread for BLE operations."""

    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self.addresses: dict[str, str] = {}  # {name: address}
        self._connect_timeout = 15.0
        self.variant: str = "unknown"  # detected from buds: "drowsy" or "kingsley"
        self.loaded_file_ids: set[int] = set()  # file IDs actually on buds

    def start(self):
        """Start the asyncio event loop in a daemon thread."""
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self.addresses = _load_addresses()
        if self.addresses:
            logger.info("Loaded %d bud address(es)", len(self.addresses))
        else:
            logger.warning("No saved bud addresses. Run scan from the web UI or 'python3 cli.py scan'.")

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(self, coro, timeout=30.0):
        """Submit a coroutine to the BLE loop and wait for its result."""
        if not self._loop:
            raise RuntimeError("BLE manager not started")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=timeout)

    @property
    def sorted_buds(self) -> list[tuple[str, str]]:
        """Return bud addresses sorted Left first."""
        return sorted(
            self.addresses.items(),
            key=lambda x: (0 if "left" in x[0].lower() else 1),
        )

    @property
    def has_buds(self) -> bool:
        return len(self.addresses) >= 1


ble = BLEManager()


# =============================================================================
# Address helpers (same format as CLI)
# =============================================================================

def _load_addresses() -> dict[str, str]:
    if _addresses_file.exists():
        result = {}
        for line in _addresses_file.read_text().strip().split("\n"):
            if "=" in line:
                name, addr = line.split("=", 1)
                result[name.strip()] = addr.strip()
        return result
    return {}


def _save_addresses(addresses: dict[str, str]):
    lines = [f"{name}={addr}" for name, addr in addresses.items()]
    _addresses_file.write_text("\n".join(lines))


def _save_address(address: str):
    _address_file.write_text(address)


# =============================================================================
# Sound ID resolution (same as CLI)
# =============================================================================

def _resolve_sound_id(sound_id: int, variant: str = "unknown") -> int:
    """Resolve a track_id to file_id if needed. Returns file_id or -1.

    Checks the detected variant first so we return a file_id that actually
    exists on the buds.
    """
    if sound_id >= 1000:
        return sound_id
    # Order the lookup so detected variant is checked first
    if variant == "drowsy":
        dicts = [SOUNDS_DROWSY, SOUNDS_KINGSLEY]
    elif variant == "kingsley":
        dicts = [SOUNDS_KINGSLEY, SOUNDS_DROWSY]
    else:
        dicts = [SOUNDS_KINGSLEY, SOUNDS_DROWSY]
    for sounds in dicts:
        for tid, (sname, fid) in sounds.items():
            if tid == sound_id:
                return fid
    return -1


# =============================================================================
# BLE operations (async, run inside BLEManager's event loop)
# =============================================================================

async def _read_bud_status(address: str, name: str, timeout: float = 10.0) -> dict:
    """Connect to a single bud and read essential state only.

    Lightweight version that reads only battery, settings, and audio data.
    Skips device name, firmware, serial, and service enumeration to keep
    the BLE interaction fast enough for repeated polling.
    """
    result = {
        "name": name,
        "address": address,
        "connected": False,
    }
    try:
        async with BleakClient(address, timeout=timeout) as client:
            result["connected"] = True

            # Settings (phone-free mode + battery fallback at byte 1)
            battery_from_settings = -1
            try:
                data = await client.read_gatt_char(Characteristic.SETTINGS)
                result["phone_free"] = bool(data[0] & 0x01) if data else False
                if data and len(data) > 1:
                    battery_from_settings = data[1]
            except Exception as e:
                logger.debug("Settings read failed on %s: %s", name, e)
                result["phone_free"] = False

            # Battery level (standard characteristic, fall back to settings byte)
            try:
                data = await client.read_gatt_char(Characteristic.BATTERY_LEVEL)
                result["battery"] = data[0] if data else battery_from_settings
            except Exception as e:
                logger.debug("Battery char failed on %s, using settings byte: %s", name, e)
                result["battery"] = battery_from_settings

            # Audio data (playback state)
            try:
                data = await client.read_gatt_char(Characteristic.AUDIO_DATA)
                if data and len(data) >= AUDIO_FRAME_SIZE:
                    is_playing = bool(data[AudioOffset.STATE] & 0x01)
                    volume = data[AudioOffset.VOLUME]
                    track_id = struct.unpack_from("<H", data, AudioOffset.TRACK_ID)[0]
                    timeout_secs = struct.unpack_from("<H", data, AudioOffset.TIMEOUT)[0]
                    remaining = struct.unpack_from("<H", data, AudioOffset.REMAINING)[0]
                    track_name = ALL_SOUNDS.get(track_id, "Unknown")
                    result["is_playing"] = is_playing
                    result["volume"] = volume
                    result["track_id"] = track_id
                    result["sound_name"] = track_name if track_id != DEFAULT_TRACK_ID else None
                    result["timeout_secs"] = timeout_secs
                    result["remaining_secs"] = remaining
                else:
                    result["is_playing"] = False
                    result["volume"] = 0
                    result["track_id"] = DEFAULT_TRACK_ID
            except Exception as e:
                logger.debug("Audio read failed on %s: %s", name, e)
                result["is_playing"] = False
                result["volume"] = 0
                result["track_id"] = DEFAULT_TRACK_ID

            # Sounds list - only read if we haven't detected loaded sounds yet
            if not ble.loaded_file_ids:
                try:
                    data = await client.read_gatt_char(Characteristic.SOUNDS)
                    if data:
                        sound_ids = []
                        for i in range(0, len(data) - 1, 2):
                            sid = struct.unpack_from("<H", data, i)[0]
                            if sid != 0:
                                sound_ids.append(sid)
                        result["sound_ids"] = sound_ids
                        # Detect variant
                        drowsy_fids = {fid for _, (_, fid) in SOUNDS_DROWSY.items()}
                        kingsley_fids = {fid for _, (_, fid) in SOUNDS_KINGSLEY.items()}
                        d_count = sum(1 for s in sound_ids if s in drowsy_fids)
                        k_count = sum(1 for s in sound_ids if s in kingsley_fids)
                        if d_count > k_count:
                            result["variant"] = "drowsy"
                        elif k_count > d_count:
                            result["variant"] = "kingsley"
                        else:
                            result["variant"] = "unknown"
                except Exception as e:
                    logger.debug("Sounds read failed on %s: %s", name, e)

            return result
    except Exception as e:
        logger.error("Failed to connect to %s: %s", name, e)
        result["error"] = str(e)
        return result


async def _connect_both(addresses: list[tuple[str, str]],
                        connect_timeout: float = 15.0):
    """Connect to both buds concurrently. Returns list of (name, client) pairs."""
    async def _connect_one(name, addr):
        client = BleakClient(addr, timeout=connect_timeout)
        await client.connect()
        return (name, client)

    tasks = [_connect_one(name, addr) for name, addr in addresses]
    return await asyncio.gather(*tasks)


async def _play_on_both(file_id: int, volume: int, timeout_secs: int,
                        phone_free: bool, addresses: list[tuple[str, str]],
                        connect_timeout: float = 15.0) -> list[dict]:
    """Play a sound on both buds with concurrent connections.

    Connects to both buds at the same time, then fires play commands
    concurrently via asyncio.gather so the gap is <100ms instead of 3s.
    """
    clients = []
    try:
        # Connect to both buds concurrently
        pairs = await _connect_both(addresses, connect_timeout)
        clients = [c for _, c in pairs]
        ctrls = [(name, SleepbudsController(client)) for name, client in pairs]

        if phone_free:
            await asyncio.gather(*(ctrl.disable_phone_free() for _, ctrl in ctrls))
            await asyncio.sleep(0.2)

        # Fire play on both simultaneously
        play_results = await asyncio.gather(
            *(ctrl.play_sound(file_id, volume, timeout_secs) for _, ctrl in ctrls),
            return_exceptions=True,
        )

        if phone_free:
            await asyncio.sleep(0.3)
            await asyncio.gather(*(ctrl.enable_phone_free() for _, ctrl in ctrls),
                                 return_exceptions=True)

        results = []
        for (bud_name, _), res in zip(ctrls, play_results):
            if isinstance(res, Exception):
                results.append({"bud": bud_name, "success": False, "error": str(res)})
            else:
                results.append({"bud": bud_name, "success": bool(res)})
        return results

    except Exception as e:
        logger.warning("Concurrent play failed (%s), trying sequential", e)
        # Fallback: sequential
        results = []
        for bud_name, addr in addresses:
            try:
                async with BleakClient(addr, timeout=connect_timeout) as client:
                    ctrl = SleepbudsController(client)
                    if phone_free:
                        await ctrl.disable_phone_free()
                        await asyncio.sleep(0.2)
                    success = await ctrl.play_sound(file_id, volume, timeout_secs)
                    if phone_free and success:
                        await ctrl.enable_phone_free()
                    results.append({"bud": bud_name, "success": success})
            except Exception as ex:
                results.append({"bud": bud_name, "success": False, "error": str(ex)})
        return results
    finally:
        for c in clients:
            try:
                await c.disconnect()
            except Exception:
                pass


async def _stop_on_both(addresses: list[tuple[str, str]],
                        connect_timeout: float = 15.0) -> list[dict]:
    """Stop playback on both buds concurrently."""
    clients = []
    try:
        pairs = await _connect_both(addresses, connect_timeout)
        clients = [c for _, c in pairs]
        ctrls = [(name, SleepbudsController(client)) for name, client in pairs]

        await asyncio.gather(*(ctrl.disable_phone_free() for _, ctrl in ctrls),
                             return_exceptions=True)
        stop_results = await asyncio.gather(
            *(ctrl.stop_playback() for _, ctrl in ctrls),
            return_exceptions=True,
        )

        results = []
        for (bud_name, _), res in zip(ctrls, stop_results):
            if isinstance(res, Exception):
                results.append({"bud": bud_name, "success": False, "error": str(res)})
            else:
                results.append({"bud": bud_name, "success": bool(res)})
        return results
    except Exception as e:
        return [{"bud": "both", "success": False, "error": str(e)}]
    finally:
        for c in clients:
            try:
                await c.disconnect()
            except Exception:
                pass


async def _set_volume_on_bud(client: BleakClient, level: int) -> bool:
    """Set volume on a single bud by re-issuing play at the new volume.

    The read-modify-write approach (set_volume) fails for volume increases
    on some firmware. Re-issuing play_sound with the current track at the
    new volume is reliable because the buds accept full audio frame writes.
    """
    ctrl = SleepbudsController(client)
    data = await client.read_gatt_char(Characteristic.AUDIO_DATA)
    if len(data) < AUDIO_FRAME_SIZE:
        return False
    is_playing = bool(data[AudioOffset.STATE] & 0x01)
    track_id = struct.unpack_from("<H", data, AudioOffset.TRACK_ID)[0]
    remaining = struct.unpack_from("<H", data, AudioOffset.REMAINING)[0]
    if not is_playing or track_id == DEFAULT_TRACK_ID:
        return False
    return await ctrl.play_sound(track_id, level, remaining)


async def _set_volume_on_both(level: int, addresses: list[tuple[str, str]],
                              connect_timeout: float = 15.0) -> list[dict]:
    """Set volume on both buds concurrently."""
    clients = []
    try:
        pairs = await _connect_both(addresses, connect_timeout)
        clients = [c for _, c in pairs]

        vol_results = await asyncio.gather(
            *(_set_volume_on_bud(client, level) for _, client in pairs),
            return_exceptions=True,
        )

        results = []
        for (bud_name, _), res in zip(pairs, vol_results):
            if isinstance(res, Exception):
                results.append({"bud": bud_name, "success": False, "error": str(res)})
            else:
                results.append({"bud": bud_name, "success": bool(res)})
        return results
    except Exception as e:
        return [{"bud": "both", "success": False, "error": str(e)}]
    finally:
        for c in clients:
            try:
                await c.disconnect()
            except Exception:
                pass


async def _set_phone_free_on_both(enabled: bool, addresses: list[tuple[str, str]],
                                  connect_timeout: float = 15.0) -> list[dict]:
    """Enable or disable phone-free on both buds concurrently."""
    clients = []
    try:
        pairs = await _connect_both(addresses, connect_timeout)
        clients = [c for _, c in pairs]
        ctrls = [(name, SleepbudsController(client)) for name, client in pairs]

        if enabled:
            pf_results = await asyncio.gather(
                *(ctrl.enable_phone_free() for _, ctrl in ctrls),
                return_exceptions=True,
            )
        else:
            pf_results = await asyncio.gather(
                *(ctrl.disable_phone_free() for _, ctrl in ctrls),
                return_exceptions=True,
            )

        results = []
        for (bud_name, _), res in zip(ctrls, pf_results):
            if isinstance(res, Exception):
                results.append({"bud": bud_name, "success": False, "error": str(res)})
            else:
                results.append({"bud": bud_name, "success": bool(res)})
        return results
    except Exception as e:
        return [{"bud": "both", "success": False, "error": str(e)}]
    finally:
        for c in clients:
            try:
                await c.disconnect()
            except Exception:
                pass


async def _set_alarm_on_both(seconds_from_now: int, sound_id: int, volume: int,
                             duration: int, fade_in: int, fade_out: int,
                             addresses: list[tuple[str, str]],
                             connect_timeout: float = 15.0) -> list[dict]:
    """Set alarm on all buds."""
    results = []
    for bud_name, addr in addresses:
        try:
            async with BleakClient(addr, timeout=connect_timeout) as client:
                ctrl = SleepbudsController(client)
                await ctrl.setup_notifications()
                success = await ctrl.set_alarm(
                    seconds_from_now, sound_id, volume,
                    duration, fade_in, fade_out,
                )
                results.append({"bud": bud_name, "success": success})
        except Exception as e:
            results.append({"bud": bud_name, "success": False, "error": str(e)})
    return results


async def _cancel_alarm_on_both(addresses: list[tuple[str, str]],
                                connect_timeout: float = 15.0) -> list[dict]:
    """Cancel alarm on all buds."""
    results = []
    for bud_name, addr in addresses:
        try:
            async with BleakClient(addr, timeout=connect_timeout) as client:
                ctrl = SleepbudsController(client)
                await ctrl.setup_notifications()
                success = await ctrl.cancel_alarm()
                results.append({"bud": bud_name, "success": success})
        except Exception as e:
            results.append({"bud": bud_name, "success": False, "error": str(e)})
    return results


async def _scan_for_buds(timeout: float = 10.0) -> list[dict]:
    """Scan for sleepbuds and save addresses."""
    devices = await scan_for_sleepbuds(timeout=timeout)
    results = []
    all_addrs = {}
    for d in devices:
        results.append({
            "name": d.name or "Unknown",
            "address": d.address,
            "rssi": getattr(d, "rssi", None),
        })
        if d.name:
            all_addrs[d.name] = d.address
    if all_addrs:
        _save_addresses(all_addrs)
        if devices:
            _save_address(devices[0].address)
    return results


# =============================================================================
# Sound catalog helpers
# =============================================================================

_ALARM_SOUND_NAMES = {"Short Ding", "Glockenspiel", "Staccato Bells",
                      "Gentle Bells", "Xylophone", "Celesta", "Sunrise"}


def _get_sound_catalog(variant: str = "unknown") -> dict:
    """Build categorized sound list for the frontend.

    Each entry includes file_ids for both variants so the frontend can
    pick whichever matches the sounds actually loaded on the buds.
    """
    sleep_sounds = []
    alarm_sounds = []

    # Build name -> {variant: (track_id, file_id)} map
    by_name: dict[str, dict] = {}
    for tid in sorted(SOUNDS_KINGSLEY):
        name, fid = SOUNDS_KINGSLEY[tid]
        by_name.setdefault(name, {})["kingsley"] = (tid, fid)
    for tid in sorted(SOUNDS_DROWSY):
        name, fid = SOUNDS_DROWSY[tid]
        by_name.setdefault(name, {})["drowsy"] = (tid, fid)

    for name in sorted(by_name):
        variants = by_name[name]
        # Pick the primary variant's IDs for track_id/file_id fields
        if variant == "drowsy" and "drowsy" in variants:
            primary = variants["drowsy"]
        elif "kingsley" in variants:
            primary = variants["kingsley"]
        else:
            primary = next(iter(variants.values()))

        entry = {
            "name": name,
            "track_id": primary[0],
            "file_id": primary[1],
        }
        # Include both variants' file_ids so frontend can match loaded sounds
        if "kingsley" in variants:
            entry["fid_kingsley"] = variants["kingsley"][1]
        if "drowsy" in variants:
            entry["fid_drowsy"] = variants["drowsy"][1]

        if name in _ALARM_SOUND_NAMES:
            alarm_sounds.append(entry)
        else:
            sleep_sounds.append(entry)

    return {
        "sleep_sounds": sleep_sounds,
        "alarm_sounds": alarm_sounds,
    }


# =============================================================================
# Flask Routes
# =============================================================================

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/status")
def api_status():
    """Read status from both buds concurrently."""
    if not ble.has_buds:
        return jsonify({"success": False, "error": "No bud addresses saved. Run scan first.", "buds": []})
    try:
        # Read both buds concurrently for faster status updates
        async def _read_all():
            tasks = [_read_bud_status(addr, name) for name, addr in ble.sorted_buds]
            return await asyncio.gather(*tasks, return_exceptions=True)

        raw = ble.run(_read_all(), timeout=20.0)
        buds = []
        for res in raw:
            if isinstance(res, Exception):
                buds.append({"connected": False, "error": str(res)})
            else:
                buds.append(res)
                if res.get("connected"):
                    # Update variant and loaded sounds from first successful read
                    variant = res.get("variant", "unknown")
                    if variant != "unknown" and ble.variant == "unknown":
                        ble.variant = variant
                        logger.info("Detected variant: %s", ble.variant)
                    sound_ids = res.get("sound_ids")
                    if sound_ids and not ble.loaded_file_ids:
                        ble.loaded_file_ids = set(sound_ids)
                        logger.info("Loaded %d sound file IDs", len(ble.loaded_file_ids))
        return jsonify({"success": True, "buds": buds,
                        "variant": ble.variant,
                        "loaded_file_ids": sorted(ble.loaded_file_ids)})
    except Exception as e:
        return jsonify({"success": False, "error": str(e), "buds": []})


@app.route("/api/sounds")
def api_sounds():
    """List available sounds."""
    catalog = _get_sound_catalog(ble.variant)
    return jsonify({"success": True, **catalog,
                    "variant": ble.variant,
                    "loaded_file_ids": sorted(ble.loaded_file_ids)})


@app.route("/api/play", methods=["POST"])
def api_play():
    """Play a sound on both buds."""
    if not ble.has_buds:
        return jsonify({"success": False, "error": "No bud addresses saved."})
    data = request.get_json(force=True)
    sound_id = data.get("sound_id")
    volume = data.get("volume", 50)
    sleep_timer = data.get("sleep_timer", 0)
    phone_free = data.get("phone_free", False)

    if sound_id is None:
        return jsonify({"success": False, "error": "sound_id required"})

    resolved = _resolve_sound_id(int(sound_id), ble.variant)
    if resolved == -1:
        return jsonify({"success": False, "error": f"Unknown sound_id {sound_id}"})

    try:
        results = ble.run(
            _play_on_both(resolved, int(volume), int(sleep_timer),
                          bool(phone_free), ble.sorted_buds),
            timeout=60.0,
        )
        all_ok = all(r.get("success") for r in results)
        return jsonify({"success": all_ok, "results": results})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/stop", methods=["POST"])
def api_stop():
    """Stop playback on both buds."""
    if not ble.has_buds:
        return jsonify({"success": False, "error": "No bud addresses saved."})
    try:
        results = ble.run(_stop_on_both(ble.sorted_buds), timeout=45.0)
        all_ok = all(r.get("success") for r in results)
        return jsonify({"success": all_ok, "results": results})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/volume", methods=["POST"])
def api_volume():
    """Set volume on both buds."""
    if not ble.has_buds:
        return jsonify({"success": False, "error": "No bud addresses saved."})
    data = request.get_json(force=True)
    level = data.get("level")
    if level is None:
        return jsonify({"success": False, "error": "level required"})
    try:
        results = ble.run(
            _set_volume_on_both(int(level), ble.sorted_buds),
            timeout=45.0,
        )
        all_ok = all(r.get("success") for r in results)
        return jsonify({"success": all_ok, "results": results})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/phone-free", methods=["POST"])
def api_phone_free():
    """Toggle phone-free mode on both buds."""
    if not ble.has_buds:
        return jsonify({"success": False, "error": "No bud addresses saved."})
    data = request.get_json(force=True)
    enabled = data.get("enabled", True)
    try:
        results = ble.run(
            _set_phone_free_on_both(bool(enabled), ble.sorted_buds),
            timeout=45.0,
        )
        all_ok = all(r.get("success") for r in results)
        return jsonify({"success": all_ok, "results": results})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/alarm", methods=["POST"])
def api_alarm():
    """Set alarm on both buds."""
    if not ble.has_buds:
        return jsonify({"success": False, "error": "No bud addresses saved."})
    data = request.get_json(force=True)
    time_str = data.get("time")
    sound_id = data.get("sound", 57)
    volume = data.get("volume", 75)
    duration = data.get("duration", 300)
    fade_in = data.get("fade_in", 30)
    fade_out = data.get("fade_out", 0)

    if not time_str:
        return jsonify({"success": False, "error": "time required (HH:MM or minutes)"})

    # Parse time
    try:
        if ":" in str(time_str):
            parts = str(time_str).split(":")
            alarm_h, alarm_m = int(parts[0]), int(parts[1])
            now = datetime.now()
            alarm_today = now.replace(hour=alarm_h, minute=alarm_m, second=0, microsecond=0)
            diff = (alarm_today - now).total_seconds()
            if diff <= 0:
                diff += 86400
            seconds_from_now = int(diff)
        else:
            seconds_from_now = int(time_str) * 60
    except (ValueError, IndexError):
        return jsonify({"success": False, "error": f"Invalid time format: {time_str}"})

    if seconds_from_now > 64800:
        return jsonify({"success": False, "error": "Alarm too far ahead. Max 18 hours."})

    resolved = _resolve_sound_id(int(sound_id), ble.variant)
    if resolved == -1:
        return jsonify({"success": False, "error": f"Unknown alarm sound {sound_id}"})

    try:
        results = ble.run(
            _set_alarm_on_both(
                seconds_from_now, resolved, int(volume),
                int(duration), int(fade_in), int(fade_out),
                ble.sorted_buds,
            ),
            timeout=45.0,
        )
        all_ok = all(r.get("success") for r in results)
        return jsonify({"success": all_ok, "results": results,
                        "seconds_from_now": seconds_from_now})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/alarm", methods=["DELETE"])
def api_alarm_cancel():
    """Cancel alarm on both buds."""
    if not ble.has_buds:
        return jsonify({"success": False, "error": "No bud addresses saved."})
    try:
        results = ble.run(_cancel_alarm_on_both(ble.sorted_buds), timeout=45.0)
        all_ok = all(r.get("success") for r in results)
        return jsonify({"success": all_ok, "results": results})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/scan", methods=["POST"])
def api_scan():
    """Scan for sleepbuds."""
    try:
        devices = ble.run(_scan_for_buds(), timeout=20.0)
        # Reload addresses
        ble.addresses = _load_addresses()
        return jsonify({"success": True, "devices": devices,
                        "saved": len(ble.addresses)})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


# =============================================================================
# Main
# =============================================================================

def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s: %(message)s",
    )

    ble.start()

    if ble.has_buds:
        print(f"Loaded {len(ble.addresses)} bud address(es):")
        for name, addr in ble.sorted_buds:
            print(f"  {name}: {addr}")
    else:
        print("No saved bud addresses.")
        print("Use the Scan button in the web UI or run 'python3 cli.py scan' first.")

    print("\nStarting Bose Sleepbuds II Web GUI...")
    print("Opening http://localhost:5055 in your browser...\n")

    # Open browser after a short delay (server needs to start first)
    threading.Timer(1.5, lambda: webbrowser.open("http://localhost:5055")).start()

    app.run(host="127.0.0.1", port=5055, debug=False, threaded=True)


if __name__ == "__main__":
    main()
