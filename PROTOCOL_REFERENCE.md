# Bose Sleepbuds II BLE Protocol Reference

Reverse-engineered from the Bose Sleep APK v3.0.11 and validated against
firmware 11.9.0 on Kingsley hardware variant.

---

## Hardware Variants

| Variant   | Codename   | Sound File IDs   | Connection Interval |
|-----------|------------|------------------|---------------------|
| Original  | Drowsy     | Even track IDs   | 30 (37.5 ms)        |
| Newer     | Kingsley   | Odd track IDs    | 15 (18.75 ms)       |

Detection: Check loaded file IDs on the Sounds characteristic against known
Drowsy vs Kingsley file ID sets. Also, serial number suffix `-Kde` indicates
Kingsley.

---

## BLE Services & Characteristics

### Device Information (0x180A)

| Characteristic     | UUID   | Properties | Notes |
|--------------------|--------|------------|-------|
| Manufacturer Name  | 0x2A29 | read       | "Bose Corporation" |
| Firmware Revision  | 0x2A26 | read       | e.g. "11.9.0" |
| Serial Number      | 0x2A25 | read       | e.g. "082613M10771098AE-Kde" |

### Audio Service (fdc34961-888e-4a93-abf1-b3490d8b231b)

| Characteristic | UUID                                   | Properties            | Size    | Purpose |
|----------------|----------------------------------------|-----------------------|---------|---------|
| Audio Data     | 1cbd5f8f-6c18-4309-9354-703e7d42a74e   | read, notify, write   | 12 bytes| Playback state |
| Sounds         | 12a3d434-c7de-4760-88c0-4f743ea55e98   | read                  | variable| File IDs on buds |
| Sync           | 1cbe5f90-6c19-430a-9355-703f7d43a74f   | read, notify, write   | 8 bytes | Synchronized playback |

### Settings Service / FE21 (0000fe21-0000-1000-8000-00805f9b34fb)

| Characteristic | UUID                                   | Properties            | Size    | Purpose |
|----------------|----------------------------------------|-----------------------|---------|---------|
| Settings       | 5e500c28-33db-4d0a-afc8-c9b6df4269bf   | read, notify, write   | 4 bytes | Phone-free, flags |
| Device Name    | 0x2A00                                 | read, write           | variable| BLE advertised name |

### V3 Update Service (c76e1666-e7c3-4432-a995-049d09cb9e90)

| Characteristic | UUID                                   | Properties              | Purpose |
|----------------|----------------------------------------|-------------------------|---------|
| Control Point  | e81359e0-9f35-483a-a46f-7c6d686daa06   | read, notify, write     | Commands / TUMBLE |
| Binary Packet  | 86d60053-6f4a-409c-9a81-93f16c4e15a0   | write-without-response  | Firmware data |

---

## Audio Data Characteristic (12-byte V2 Format)

The Audio Data characteristic controls playback. **Firmware 11.x requires the
full 12-byte V2 format.** Writing only 8 bytes (V1 format) causes ATT Error 66
(Write Request Rejected).

### Byte Layout (Little-Endian)

| Offset | Size  | Field          | Description |
|--------|-------|----------------|-------------|
| 0      | 1     | state          | Bit 0 = playing (1=play, 0=stop) |
| 1      | 1     | volume         | 0-255 (typically 0-100) |
| 2-3    | 2     | track_id       | Sound track ID (uint16 LE) |
| 4-5    | 2     | masking_timeout| Total play duration in seconds (0=indefinite) |
| 6-7    | 2     | time_remaining | Seconds remaining (set = masking_timeout to start) |
| 8-9    | 2     | fade_in        | Fade-in duration in seconds |
| 10-11  | 2     | fade_out       | Fade-out duration in seconds |

### Write Type -- LEFT vs RIGHT BUD DIFFERENCE (CRITICAL)

**The Left and Right buds require DIFFERENT write types for Audio Data:**

| Bud   | Write Type Required          | bleak parameter   | Notes |
|-------|------------------------------|-------------------|-------|
| Left  | Write-without-response       | `response=False`  | `response=True` returns ATT error 66 |
| Right | Write-with-response          | `response=True`   | `response=False` is silently ignored |

The APK on Android uses `BleWriterRelaxedComparator` which may handle this
transparently. On macOS with bleak, each write type must be tried.

**Recommended approach:** Try `response=True` first. If it raises an exception
(ATT error 66 on Left bud), fall back to `response=False`. This covers both buds.

The APK sends the same command to both buds via `applyToBoth()` -- the Android
BLE stack may negotiate the write type automatically per-peripheral, masking
this Left/Right difference.

### Example: Play Warm Static at volume 50

```
01 32 4F 7B 00 00 00 00 00 00 00 00
```
- `01` = playing
- `32` = 50 (volume)
- `4F 7B` = 31567 (file_id for Warm Static on Kingsley, LE)
- remaining bytes zero = indefinite, no fade

### Example: Stop playback

```
00 00 A0 FF 00 00 00 00 00 00 00 00
```
- `00` = not playing
- `00` = volume 0
- `A0 FF` = 0xFFA0 = 65440 (DEFAULT_TRACK_ID / no sound)

### Track ID vs File ID -- CONFIRMED BEHAVIOR

The Sleepbuds use **two ID systems**:

- **track_id** (small numbers 26-103): Used by the APK internally, but
  **NOT accepted by the firmware** in Audio Data writes.
- **file_id** (large numbers 3631-58776): Used in **both** the Sounds
  characteristic AND the Audio Data characteristic.

**CONFIRMED:** The firmware requires **file_ids** in the Audio Data
characteristic for writes. Writing a track_id (small number) is silently
ignored. The APK's PlaybackState uses track_ids, but the BLE layer may
translate them before writing -- or newer firmware changed this behavior.

When reading the Audio Data characteristic, the firmware returns the file_id
of the current/last sound.

---

## Sounds Characteristic Format

The Sounds characteristic (`12a3d434`) returns a list of file IDs present on
the buds.

### Format

```
[header: 4 bytes] [file_id_1: uint16 LE] [file_id_2: uint16 LE] ... [0xFFA0 terminator]
```

- First 4 bytes: header (purpose unclear, observed: `01 00 02 00`)
- Remaining bytes: pairs of little-endian uint16 file IDs
- List ends with `0xFFA0` (65440) as sentinel/terminator

---

## Settings Characteristic (4 bytes)

### Byte 0: Flags

| Bit | Mask | Name           |
|-----|------|----------------|
| 0   | 0x01 | phone_free     |
| 1   | 0x02 | has_been_renamed |
| 4   | 0x10 | bud_in_case    |
| 5   | 0x20 | has_new_logs   |

### Byte 1: Battery (from settings)

Battery percentage (0-100).

### Phone-Free Mode

- **Enable:** Write `01 00 00 00` to Settings characteristic
- **Disable:** Write `00 00 00 00` to Settings characteristic

When phone-free is enabled, the buds continue playing the last selected sound
without an active BLE connection.

---

## Sync Characteristic (1cbe5f90)

Used for **synchronized playback** (PlayInFuture) when both buds need to start
at the same time. Contains timing/sync data.

### Sync Commands (single byte writes)

| Command       | Value | Purpose |
|---------------|-------|---------|
| BEGIN_SYNC    | 0x54  | Start sync process |
| SYNC_OFFSET   | 0x55  | Set time offset |
| SYNC_CLOCK    | 0x7F  | Synchronize clocks |
| TEST_OFFSET   | 0x5F  | Test offset |
| READ_CLOCK    | 0x00  | Read current clock |
| READ_DRIFT    | 0x80  | Read clock drift |

---

## Control Point Commands

Commands are sent to the Control Point characteristic (`e81359e0`) on the V3
Update Service. Format: `[opcode: 1 byte] [sub_module: 1 byte] [payload...]`

### Sub-Module 3: TUMBLE File Transfer

| Command         | Opcode | Payload |
|-----------------|--------|---------|
| QUERY_DEVICE    | 01 03  | none |
| FILE_PROPERTIES | 02 03  | none |
| CREATE_SOUND    | 03 03  | sound_id:u16 + size:u32 |
| DELETE_FILE     | 04 03  | file_id:u16 |
| START_TRANSFER  | 05 03  | sound_id:u16 + cluster:u16 + pkts_per_block:u8 + timeout:u8 |
| QUERY_STATE     | 06 03  | none |
| FLOW_CONTROL    | 07 03  | (notification only) |
| CANCEL          | 08 03  | none |
| CONFIRM_CLUSTER | 09 03  | crc:u64 |
| END             | 0A 03  | crc:u64 |
| CREATE_FILE     | 0B 03  | file_id:u16 + size:u32 + metadata |

### ACTIVATE_GROUP (Firmware Update Only)

| Command         | Opcode | Payload |
|-----------------|--------|---------|
| ACTIVATE_GROUP  | 08 01  | control_mask:u8 + major:u8 + minor:u8 + patch:u8 |

Control mask bits: 0x01=bud, 0x02=case, 0x04=radio, 0x40=setVersionOnly, 0x80=clear.

**This is a firmware update activation command, NOT a bud setup command.**
It activates a previously-transferred firmware image. Without a pending firmware
update, it returns `0x43` (ACTIVATE_STATUS_ERROR) with per-component status:
- 0x8D = UMBLE_STATUS_BAD_CRC (no valid firmware to activate)
- 0x40 = component idle/ready

### Connection Parameter Change

| Command  | Opcode | Payload |
|----------|--------|---------|
| CONN_PARAM | D0 00 | min:u16 + max:u16 + latency:u16 + supervision:u16 |

---

## TUMBLE File Transfer Protocol

For uploading audio to the buds over BLE.

### Audio Format

- Sample rate: 8192 Hz
- Bit depth: 24-bit (3 bytes per sample)
- Channels: Mono (one file per earbud)
- Byte order: Little-endian
- No header, raw PCM only

### Transfer Hierarchy

```
File
 +-- Cluster (32768 bytes each)
      +-- Block (packets_per_block * bytes_per_packet)
           +-- Packet (16 bytes default)
```

### Transfer Sequence

1. `QUERY_DEVICE` - Get device properties
2. Set fast connection interval (15 or 30 depending on variant)
3. `CREATE_SOUND` - Create sound entry (sound_id + total size)
4. `CREATE_FILE` - Create file entry (file_id + total size)
5. For each cluster:
   a. `START_TRANSFER` - Begin cluster (sound_id + cluster_offset)
   b. Write block data to Control Point (write-without-response for speed)
   c. Wait for FLOW_CONTROL notifications (BLOCK_COMPLETE / BLOCK_TIMEOUT)
   d. `CONFIRM_CLUSTER` - Verify CRC (except last cluster)
6. `END` - Finalize with full file CRC

### Flow Control Status Codes

| Status          | Code | Meaning |
|-----------------|------|---------|
| BLOCK_COMPLETE  | 0x86 | Block received OK, send next |
| BLOCK_TIMEOUT   | 0x87 | Block timed out, resend |
| CLUSTER_COMPLETE| 0xCF | Cluster done |
| FILE_COMPLETE   | 0x93 | All data received |
| BAD_CRC         | 0x8D | CRC mismatch, cluster corrupted |

---

## Known Sound IDs

### Kingsley Variant (Firmware 11.x)

| Track ID | File ID | Name |
|----------|---------|------|
| 27       | 13198   | Rustle |
| 29       | 43402   | Shower |
| 31       | 10972   | Swell |
| 33       | 58776   | Tranquility |
| 35       | 31567   | Warm Static |
| 47       | 54675   | Sunrise |
| 49       | 25575   | Celesta |
| 51       | 37901   | Short Ding (alarm) |
| 53       | 3632    | Glockenspiel (alarm) |
| 55       | 32302   | Staccato Bells (alarm) |
| 57       | 28072   | Gentle Bells (alarm) |
| 59       | 9145    | Xylophone (alarm) |
| 76       | 20000   | Rinse |
| 80       | 20004   | Fabled |
| 81       | 20005   | Starboard |
| 83       | 20007   | Gilded Dream |
| 86       | 20010   | Outbound |
| 93       | 20017   | Ode |
| 94       | 20018   | Wanderlust |
| 95       | 20019   | Boardwalk |
| 103      | 20028   | Windowseat |

### Drowsy Variant

| Track ID | File ID | Name |
|----------|---------|------|
| 26       | 14373   | Rustle |
| 28       | 6626    | Shower |
| 30       | 16444   | Swell |
| 32       | 31258   | Tranquility |
| 34       | 8278    | Warm Static |
| 45       | 14145   | Boardwalk |
| 46       | 54674   | Sunrise |
| 48       | 25574   | Celesta |
| 50       | 37900   | Short Ding (alarm) |
| 52       | 3631    | Glockenspiel (alarm) |
| 54       | 32301   | Staccato Bells (alarm) |
| 56       | 28071   | Gentle Bells (alarm) |
| 58       | 9144    | Xylophone (alarm) |

---

## Key Discoveries & Gotchas

1. **File IDs required for playback** (CONFIRMED): The firmware only accepts
   file_ids (large numbers like 31567) in Audio Data writes. Track_ids (small
   numbers like 35) are silently ignored. The APK uses track_ids internally
   but the firmware-level characteristic requires file_ids.

2. **Write type differs per bud** (CONFIRMED): Left bud requires
   write-without-response (`response=False`); Right bud requires
   write-with-response (`response=True`). Using the wrong type silently
   fails (Left returns ATT error 66 with-response; Right ignores
   without-response). Try with-response first, fall back to without-response.

3. **12-byte V2 frame required**: Firmware 11.x (Kingsley) requires the full
   12-byte frame. The extra 4 bytes (fade_in, fade_out) can be zero.

4. **Single-bud connection**: Each BLE connection controls ONE bud. The saved
   address connects to the Left bud only. To control both, connect to both
   addresses (Left and Right are separate BLE peripherals).

5. **Control Point is on V3 Update Service**: Not on the Drowsy/Settings
   service. UUID `e81359e0` lives under service `c76e1666`, not under `fe21`.

6. **macOS CoreBluetooth RSSI**: The `BLEDevice.rssi` attribute may not exist
   on the macOS backend. Use `getattr(device, "rssi", None)`.

7. **Sounds characteristic header**: First 4 bytes are a header, not file IDs.
   Parse file IDs starting at offset 4. List terminates with 0xFFA0.

8. **Phone-free mode**: Simple 4-byte write to Settings characteristic.
   `01 00 00 00` to enable, `00 00 00 00` to disable.

9. **V9 PlayInFuture**: Firmware 11.x supports a synchronized playback
   mechanism via the Control Point characteristic (PlayInFutureCharacteristic).
   This sends an 18-byte command that triggers both buds simultaneously.
   Direct Audio Data writes only affect the connected bud.

10. **TWS Architecture -- APP CONNECTS TO BOTH BUDS**: The Sleepbuds are TWS
    but the app maintains TWO separate BLE connections (one per bud) via
    `LeftRightPair<HypnoBleManager>`. Commands are sent to BOTH buds
    independently using `applyToBoth()`. The Left bud does NOT relay to the
    Right bud -- each bud receives its own BLE write.

11. **Right bud requires write-with-response** (CONFIRMED): Direct Audio Data
    writes to the Right bud were silently ignored because we used
    write-without-response (`response=False`). The Right bud requires
    write-with-response (`response=True`). Once the correct write type is
    used, both buds accept Audio Data writes identically. See item 2.

12. **macOS CoreBluetooth UUID format**: On macOS, BLE device addresses are
    represented as UUIDs (e.g., `0E627C77-ABBF-16D4-1BF2-1E8E17018966`), not
    MAC addresses. These UUIDs can be ephemeral and may change. A fresh scan
    may be needed if a saved address stops working.

---

## TWS Architecture & Both-Bud Playback

### Dual-Connection Model (from APK analysis)

The Bose Sleep app maintains **TWO separate BLE connections** -- one to each
bud. Key classes:

- `HypnoBleConnectionManager`: Manages `LeftRightPair<HypnoBleManager>`
- `connectToLeftDevice()` / `connectToRightDevice()` -- separate connections
- `DefaultBudAudioDistiller`: Orchestrates audio writes to both buds

All audio commands use `bleManagers.applyToBoth()` which sends the **same
command to both buds sequentially** through their independent BLE connections.

**The Left bud does NOT relay to the Right bud.** Each bud receives and
processes its own BLE write independently.

### Why Direct Audio Data Writes Failed on Right Bud -- RESOLVED

When we tested direct Audio Data writes to both buds:
- Left bud: audio state changed, sound played
- Right bud: write succeeded (no BLE error), but audio state unchanged

**Root cause: Wrong write type.** The Left bud accepts write-without-response
(`response=False`) while the Right bud requires write-with-response
(`response=True`). Using without-response on the Right bud is silently ignored
at the firmware level -- no BLE error, but the data is discarded.

**Fix:** Try `response=True` first. If it throws (ATT error 66 on Left bud),
retry with `response=False`. This handles both buds correctly.

### PlayInFuture (V9 Synchronized Playback)

The app's PRIMARY playback mechanism. Sent to **BOTH buds** independently
via their respective Control Point characteristics.

#### PlayInFuture Command Format (18 bytes)

Sent to Control Point characteristic (`e81359e0`) on V3 Update Service.

| Offset | Size | Field           | Description |
|--------|------|-----------------|-------------|
| 0      | 1    | opcode          | `0x01` (PLAY_IN_FUTURE) |
| 1      | 1    | sub_module      | `0xBB` (audio sub-module, decimal 187) |
| 2-8    | 7    | bud_time        | Timing data from Sync characteristic for sync |
| 9-10   | 2    | file_id         | Sound file ID (uint16 LE) |
| 11     | 1    | volume          | 0-255 |
| 12-13  | 2    | masking_timeout | Play duration in seconds (int16 LE, 0=indefinite) |
| 14-15  | 2    | fade_in         | Fade-in seconds (int16 LE) |
| 16-17  | 2    | fade_out        | Fade-out seconds (int16 LE) |

#### BudTime Format (7 bytes)

The bud's internal clock uses this 7-byte format:

| Byte | Field          | Range   |
|------|----------------|---------|
| 0    | Hours          | 0-23    |
| 1    | Minutes        | 0-59    |
| 2    | Seconds        | 0-59    |
| 3-4  | Milliseconds   | uint16 LE, 0-999 |
| 5-6  | Microseconds   | uint16 LE, 0-999 |

#### Sync Characteristic → BudTime

The Sync characteristic returns 8 bytes: `[type_byte] [BudTime 7 bytes]`

Example: `00 0d 01 00 65 01 00 00`
- type = 0x00
- hours = 13, minutes = 1, seconds = 0, ms = 357, us = 0
- Wall time: 13:01:00.357

#### Timing in PlayInFuture Command

Copy **BudTime bytes 1-6** (skip hours) into cmd[2..7]:
- cmd[2] = minutes
- cmd[3] = seconds
- cmd[4-5] = milliseconds (uint16 LE)
- cmd[6-7] = microseconds (uint16 LE)

Then add ~750ms offset to allow synchronization delay. Handle carry:
ms + 750 → if >= 1000, carry into seconds → if >= 60, carry into minutes.

**Zero timing = TIMING_ERROR (0x09).** The bud requires valid timing data.

**Wrong index (including hours) = INVALID_PARAM (0x03).** Must skip hours.

#### Cancel PlayInFuture

| Offset | Size | Field      | Value |
|--------|------|------------|-------|
| 0      | 1    | opcode     | `0x02` (CANCEL_PLAY_IN_FUTURE) |
| 1      | 1    | sub_module | `0xBB` |

#### Response Codes

The Control Point sends a notification response. Format: `[code] [echo_opcode] [echo_submodule]`

| Code | Name                | Meaning |
|------|---------------------|---------|
| 0x00 | SUCCESS             | Command accepted |
| 0x02 | NOT_SUPPORTED       | Command not supported |
| 0x03 | INVALID_PARAM       | Invalid parameter in command |
| 0x04 | PARAM_UPDATE_FAIL   | Parameter update failed |
| 0x05 | REQUEST_REJECTED    | Request rejected |
| 0x06 | TIMEOUT             | Operation timed out |
| 0x07 | ALREADY_BONDED      | Already bonded |
| 0x08 | PARAMS_ALREADY_MET  | Already in requested state |
| 0x09 | TIMING_ERROR        | Timing synchronization error |
| 0x0C | RESPONSE_BUSY       | Device busy |
| 0xFF | GENERALIZE_FAILURE  | General failure |

The APK retries PlayInFuture up to 3 times on non-SUCCESS responses.

#### Fallback Strategy

If PlayInFuture returns an error or no response, fall back to a direct
Audio Data write. This works on BOTH buds when using the correct write type
(see "Write Type" section above).

#### APK Source: PlayInFutureCharacteristic

From `DefaultBudAudioDistiller.prepareSyncedSound()`:
1. Check both buds support syncing AND both are connected
2. Create `PlayInFutureCharacteristic` with audio data and timing
3. `applyToBoth()` → `writeSyncedAudioDataWithoutQueue()` on each bud
4. Each bud's `HypnoBleManager` writes 18 bytes to CONTROL_POINT_V3
5. Uses `BleQueueLessWriter` with `reliableWrite=true` (atomic delivery)
6. Waits for notification response from BOTH buds
7. Retries up to 2 times if sync fails (`ProcessingPlayInFuture.retriesAvailable=2`)

Non-synced fallback: `writeAudioDataWithoutQueue()` writes to AUDIO_DATA
characteristic on both buds (also via `applyToBoth()`).

---

## Testing Results Log

### Test 1: Direct Audio Data Write with track_id

```
python3 cli.py play 35 --volume 50
```
- Write-with-response: ATT error 66 (rejected)
- Write-without-response: Sent OK, but audio state UNCHANGED
- Cause: track_id 35 not accepted by firmware
- Result: FAILED (silent ignore)

### Test 2: Direct Audio Data Write with file_id

```
python3 cli.py play 31567 --volume 50
```
- Write-without-response: Sent OK
- Audio state changed: `006475760000000000000000` -> `01324f7b0000000000000000`
- `01` = playing, `32` = vol 50, `4F7B` = 31567 LE
- Result: SUCCESS -- Left bud plays Warm Static

### Test 3: Direct Write to Both Buds (--both)

```
python3 cli.py play 35 --volume 50 --both
```
- Left bud: Playing! (direct Audio Data write works)
- Right bud: "Write sent but not playing" (direct write silently ignored)
- Result: PARTIAL -- Left only. Right bud ignores direct writes.

### Test 4: PlayInFuture via Left Bud Only

```
python3 cli.py play 35 --volume 50 --both
```
- PlayInFuture sent to Left bud's Control Point only
- Left bud: plays (fell back to direct write after PlayInFuture)
- Right bud: still nothing
- Cause: Wrong approach -- APK sends PlayInFuture to BOTH buds
- Result: FAILED -- need to send to both buds

### Test 5: PlayInFuture to BOTH Buds (concurrent)

```
python3 cli.py play 35 --volume 50 --both --debug
```
- Right bud connected, Left bud NOT FOUND (concurrent connection issue)
- Right bud: PlayInFuture sent, response `0301bb` = **INVALID_PARAM (0x03)**
- Fell back to direct Audio Data write on Right bud (no effect)
- Left bud: "Device not found" (macOS can't connect to 2 buds at once)
- Command sent: `01bb0d01ee670100004f7b32000000000000`
- Sync clock read: `000d010065010000`
- Cause: INVALID_PARAM likely due to wrong timing byte format.
  We used absolute clock + 750ms offset. APK uses BudTime.fromOffset(750ms)
  which is a RELATIVE offset, not absolute clock manipulation.
- Also: macOS CoreBluetooth fails with concurrent BLE connections
- Result: FAILED

### Test 6: Zero timing bytes

- Both buds returned TIMING_ERROR (0x09)
- Firmware requires valid timing data, rejects zeros
- Result: FAILED

### Test 7: Fixed timing (correct BudTime indexing) + sequential

- Off-by-one bug fixed: use clock_data[2..7] not [1..6]
- Left bud: PlayInFuture SUCCESS
- Right bud: PlayInFuture SUCCESS (sequential, separate connections)
- Right bud still did not produce audio (write-type issue, not yet known)
- Result: PARTIAL -- protocol correct but Right bud silent

### Test 8: Both connections held open + PlayInFuture

- Both buds connected simultaneously on macOS
- Both buds returned INVALID_PARAM (0x03)
- macOS CoreBluetooth concurrent connections break PlayInFuture
- Result: FAILED

### Test 9: ACTIVATE_GROUP command

- Sent opcode 0x08, sub_module 0x01 to both buds
- Both returned 0x43 (ACTIVATE_STATUS_ERROR)
- Response: `430801008d01400240`
  - BUD component: 0x8d = UMBLE_STATUS_BAD_CRC (no firmware update pending)
  - CASE: 0x40, RADIO: 0x40
- ACTIVATE_GROUP is a firmware update command, not a bud setup command
- Result: NOT APPLICABLE (wrong command for our purpose)

### Test 10: Phone-free mode enables autonomous playback

- Enabling phone-free mode on Right bud triggered playback
- Right bud was playing file_id 30325 (unknown system sound) at volume 100
- Ear-piercing rising tone -- firmware-level stored audio state
- Disabling phone-free stopped audio but bud enters "lost/find" mode
- Audio Data writes with `response=False` completely ignored on Right bud
- Result: BREAKTHROUGH -- Right bud hardware works, write type is the issue

### Test 11: rawplay diagnostic -- write-with-response (THE FIX)

```
python3 cli.py rawplay 30325 --volume 20 -a <right_bud>
```
- BEFORE: playing=True vol=100 track=30325
- Write-without-response (`response=False`): **NO CHANGE** -- silently ignored
- Write-with-response (`response=True`): **CHANGED** -- vol now 20
- Result: **ROOT CAUSE FOUND** -- Right bud requires write-with-response

### Test 12: Both buds playing with adaptive write type

```
python3 cli.py play 35 --volume 50 --both
```
- Controller tries `response=True` first, falls back to `response=False`
- Left bud: Playing! (via write-without-response fallback)
- Right bud: Playing! (via write-with-response)
- Both show: `playing=True state=01324f7b0000000000000000`
- Result: **SUCCESS -- BOTH BUDS PLAYING**

---

## Device Addresses (Our Hardware)

| Bud   | Role      | macOS UUID |
|-------|-----------|------------|
| Left  | Primary   | `0E627C77-ABBF-16D4-1BF2-1E8E17018966` |
| Right | Secondary | `778BECF3-C23E-2EA3-5B06-3032A4066FC0` |

Firmware: 11.9.0 / Kingsley variant / Serial suffix: `-Kde`

---

## APK Source Classes (for further reference)

| Class | Package | Purpose |
|-------|---------|---------|
| PlaybackState | com.bose.bosesleep.audio.playbackstate | 12-byte audio frame builder |
| PlaybackController | com.bose.bosesleep.audio.playbackstate | Writes audio to characteristic |
| BudAudioCharacteristic | com.bose.corporation.bosesleep.ble.characteristic.audio | V1 8-byte format |
| BudAudioCharacteristicV2 | com.bose.corporation.bosesleep.ble.characteristic.audio | V2 12-byte format |
| SyncCommand | com.bose.bosesleep.audio.sync | Sync characteristic operations |
| HypnoInterfaceV5Impl | com.bose.corporation.bosesleep.ble.manager | V5 firmware interface |
| HypnoInterfaceV9Impl | com.bose.corporation.bosesleep.ble.manager | V9 firmware interface |
| DefaultBudAudioDistiller | com.bose.corporation.bosesleep.audio.distiller | Audio write orchestration |
| HypnoBleManager | com.bose.corporation.bosesleep.ble.manager | BLE write operations |
| DrowsyUUIDs | com.bose.corporation.bosesleep.util | UUID constant definitions |
