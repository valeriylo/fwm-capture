# YC Onion slider BLE protocol (reverse-engineering notes)

These notes describe traffic captured from **YC Onion 7.7.1** controlling one
motorized slider on macOS. Values marked as confirmed were observed repeatedly
in both directions. Unknown fields must not yet be treated as stable API.

## BLE transport

- GATT service: `0000FFE0-0000-1000-8000-00805F9B34FB` (confirmed by direct scan)
- write characteristic: `FFE1` (`write` and `write-without-response`)
- notification characteristic: `FFE2` (`notify` and `indicate`)
- ATT payload used by the app: 20 bytes

Captured advertisement:

```text
name              Onion BLE+RF 2
local name        HG-ZYBE1A4F7
manufacturer ID   1284
manufacturer data 100A02 CE5FB902E1A4F7 00
```

The seven-byte protocol device ID can therefore be recovered from bytes 3..9
of manufacturer data whose prefix is `100A02`.

The first byte of every ATT value is a fragmentation marker. The remaining 19
bytes belong to the logical protocol frame:

| Marker | Meaning |
|---|---|
| `00` | complete frame |
| `40` | first fragment |
| `80` | intermediate fragment (inferred; not yet needed by captured packets) |
| `C0` | final fragment |

For example, a 20-byte logical command is written as `40 + first 19 bytes`,
then `C0 + final byte`.

## Logical frame

All multi-byte integers seen so far are big-endian.

| Offset | Size | Meaning |
|---:|---:|---|
| 0 | 1 | magic: `5A` |
| 1 | 1 | protocol version: `02` |
| 2 | 1 | device type: `02` (motor) |
| 3 | 7 | device ID; captured unit: `CE5FB902E1A4F7` |
| 10 | 2 | payload length |
| 12 | 2 | command ID |
| 14 | N | payload |
| 14+N | 2 | CRC-16, big-endian |

CRC parameters (confirmed against requests and responses of several lengths):

```text
width   = 16
poly    = 0x1021
init    = 0xACE1
refin   = false
refout  = false
xorout  = 0x0000
```

The CRC covers the complete logical frame from `5A` through the payload. BLE
fragment markers are not included.

## Confirmed commands

| Command | Meaning | Payload |
|---:|---|---|
| `0002` | request status | empty |
| `0101` | continuous manual jog | signed int32 speed |
| `0102` | stop manual jog | empty |
| `0103` | go to coordinate | target int32 + speed int32 (confirmed: stops exactly on target) |
| `0201` | start configured A/B pass | 6 bytes; field meanings partly unknown |
| `0202` | pause configured A/B pass | empty |
| `0205` | configure A/B pass | 21 bytes; see capture below |

Responses set bit 15 of the command (`0101` → `8101`, `0205` → `8205`).

### Manual movement

```text
left press:  cmd=0101 payload=FFFEDBD0  (-74800)
right press: cmd=0101 payload=00012430  (+74800)
release:     cmd=0102 payload=<empty>
```

The buttons `Set A Point` and `Set B Point` did **not** produce a dedicated BLE
write. The app stores the current signed int32 coordinate from the `8002` status
response locally.

### Status payload, normal/manual mode

The stable prefix of the `8002` payload is:

```text
offset 0..2   controller state prefix (`00 00 01` when the motor status is ready)
offset 3..6   signed int32 current speed
offset 7..10  signed int32 current coordinate
offset 11     battery percent (inferred; 0x13 matched the app's 19% low-battery warning)
offset 12..15 last configured A coordinate
offset 16..19 last configured B coordinate
```

The tested A/B coordinates were `0x00002776` (A) and `0x00007590` (B).
Other status fields remain unnamed until additional controlled captures.

A direct connection outside the companion app returned model `1006`, firmware
`1.0.0`, manufacturer `Onion`, coordinate `10102`, speed `0`, and battery byte
`19`. The web service treats 20% and below as low battery.

The device can also return a valid three-byte `8002` payload `00 00 00`. This
means the BLE module answered but the motor controller did not provide the
coordinate/battery block. The web service keeps the Bluetooth connection alive,
reports status as not ready, retries status polling, and blocks movement until a
normal 22-byte response is received. Power-cycling or charging the motor is the
safe recovery path for this state.

### Video A/B pass configuration

The 21-byte payload was stable across three B→A tests:

```text
00 01 01 | point A (int32) | point B (int32) | speed (int32) | 02 00 00 46 02 00
```

The prefix and suffix meanings are still unknown. With A=`00002776` and
B=`00007590`, the app produced:

| App setting | Speed in `0205` | Status speed while moving |
|---:|---:|---:|
| 20% | `000000A7` = 167 | `FFFFFF59` = -167 |
| 50% | `000003C4` = 964 | `FFFFFC3C` = -964 |
| 100% | `00012430` = 74800 | `FFFEDBD0` = -74800 |

This confirms the sign is the direction and the magnitude is the configured
speed. The percent-to-speed curve is strongly nonlinear; 100% is 77.6 times
the 50% value. It may include a special maximum-speed endpoint rather than be
a simple percentage scale. A replacement UI should therefore expose or
calibrate the integer velocity directly instead of assuming linear percent.

Exact `0205` payloads:

```text
20%:  0001010000277600007590000000A7020000460200
50%:  0001010000277600007590000003C4020000460200
100%: 000101000027760000759000012430020000460200
```

Start and pause packets captured for the B→A pass:

```text
start: cmd=0201 payload=020100000000
pause: cmd=0202 payload=<empty>
```

## Reproducible macOS capture

The App Store build logs every write and notification through Foundation. A
read-only capture can be made while operating one control at a time:

```bash
/usr/bin/log stream --style compact --level debug \
  --predicate 'process == "YCOnion" AND eventMessage CONTAINS "数据包"'
```

The codec and capture-backed tests live in
`services/slider/yc_onion_protocol.py` and `tests/test_yc_onion_protocol.py`.
The Bleak connection owner and FastAPI routes live in
`services/slider/service.py` and `services/web_api/routers/slider.py`.

## Movement safety in the web controller

Continuous jog command `0101` remains active until the motor receives `0102`;
losing a browser event is therefore unsafe. The web controller uses several
independent protections:

- point-setup jog speed defaults to `964`, not the maximum `74800`;
- browser jog and stop requests are serialized so a late start cannot overtake stop;
- while a direction button is held, the browser sends a 500 ms heartbeat;
- the server automatically sends stop after 1.5 seconds without a heartbeat;
- pointer release/cancel, focus loss, page hide and component teardown send stop;
- a red `STOP` button is shown while connected;
- `Аварийный стоп слайдера` is available while disconnected and performs a
  fresh scan, temporary connection, `0102`, and disconnect;
- every new managed connection sends `0102` before its first status request.


## Hardware findings, model 1006 / firmware 1.0.0 (2026-12)

Measured directly with the web controller:

- **Every command is acknowledged** with `cmd | 0x8000`. Payloads: `8101`
  (jog) `0000` + int32 coordinate, `8102` (stop) `00` + int32 coordinate at
  the moment of the stop, `8103` (go-to) `00` + int32 start coordinate.
- **A frame sent while the controller is still processing the previous one is
  silently dropped** (observed for a status request ~1 ms after a jog, and for
  jogs ~30 ms after a status response). The driver therefore sends a command
  only after the previous acknowledgement and retries when no ack arrives
  within 0.6 s (stop: up to 6 attempts).
- **Status is answered while moving** (~120 ms round trip), so the position
  can be traced during a pass.
- **Speed command = coordinate units per second.** Go-to at 300/800/1000
  measured 289–300/803/992 u/s; a 2500-unit pass at 800 took 3.112 s
  (expected 3.125 s). Motion starts ~0.14–0.2 s after the command.
- **Go-to `0103`** drives at the commanded speed and stops exactly on the
  target (error 0 in every test). Stop `0102` interrupts a go-to.
- Jog coasts ≈ 0.06 s × speed after stop.
- Units without a battery (mains adapter) report battery byte `0`; the
  service reports `external_power: true` instead of a low battery.

The automated controller uses go-to for both positioning and the scan pass;
continuous jog is only used for manual point setup behind the heartbeat
watchdog.
