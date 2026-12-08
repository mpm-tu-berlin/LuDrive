# HyDrive BLE protocol (reverse-engineered)

Source: `HyDrive Control Suite.exe` (LabVIEW 2015 SP1, built 2016-08). The EXE
embeds an RSRC archive holding an XOR-obfuscated ZIP of 228 compiled VIs.
Block diagrams are stripped. Facts below come from three sources:
- VI constants (data-space default fill, decoded with pylabview)
- VI type tables
- disassembly of the compiled x86 code (capstone)

Manual cross-checks cite *HyDrive – Electric Vehicle Trainer, Bedienungsanleitung v1.0 (2015)*.

Confidence: **C** = confirmed by code/constants; **P** = provisional (layout
inferred, needs a hardware check).

## Transport

| | |
|---|---|
| Original PC side | Bluegiga **BLED112** USB dongle, BGAPI over virtual COM, 115200 8N1 (C) |
| Car side | BLE peripheral advertising as **`EtudeCar`** (confirmed on hardware; the app's log text says "Etude B car"). Every car has the same name, so tell cars apart by address |
| Pairing | none (manual p45–46) |
| Device selection | by address + RSSI only (dialog "Select Bluetooth Connection") |
| Address notation | old UI shows the 6 BGAPI address bytes LSB-first, e.g. `73037F800700` = MAC `00:07:80:7F:03:73`. `00:07:80` is the Bluegiga OUI, so every car's ID ends in `800700` (C). macOS shows a per-Mac UUID instead and never the MAC. |
| Scan | `gap_discover(generic)` = `00 01 06 02 01`, 30 s timeout; stop = `00 00 06 04` (C) |
| Telemetry | `attclient_read_long(conn, handle=0x0012)`, i.e. **polling**, no notifications (C) |
| Command | `attclient_attribute_write(conn, handle=0x000F, 11 bytes)`, waits for completion (C) |

macOS (CoreBluetooth) hides ATT handles. Use `demo_motor.py discover` once on
Linux or Windows, or read the UUIDs from the GATT dump, then pass
`--write-uuid/--read-uuid`.

## Command packet: 11 bytes, little-endian (C)

Built by `subvi_interprete-user-data.vi`. Each field is flattened, then
byte-reversed, then concatenated in this order. The app's built-in default
`01 00 00 00 00 00 00 00 00 01 00` matches this layout byte for byte.

| Byte | Type | Content | Scaling |
|---|---|---|---|
| 0–1 | u16 | constant `1` (header/version) | – |
| 2 | u8 | flags: b0 supercap, b1 fuel cell, b2 FC/SC series (0 = parallel), b3 brake, b4 charge system battery | – |
| 3 | i8 | vehicle power %; **if brake: recuperation % × 0.6** | saturating to I8 |
| 4 | i8 | test-bench power % × 0.5 | saturating |
| 5–6 | u16 | electronic load | A × 1000 (mA); manual max 1 A |
| 7–8 | u16 | electrolyzer set voltage | V clamped 0–4, × 1000 (mV) |
| 9 | u8 | sample period | 100 ms units (default 1 = 0.1 s, manual p59/p86: 0.1–5 s) |
| 10 | u8 | fan | flow cm³/s × 0.16233766 (= %, 616 cm³/s ≈ 100 %) |

Reverse gear is **not** in this VI. The GUI sends a negative byte 3
(confirmed on hardware). The manual (p59) allows reverse only off the test
bench.

**Brake flag (hardware observation, 2026-12-08):** with b3 set, byte 3 =
recuperation × 0.6 and the bench motor off, the car motor kept running. Byte 3
therefore still acts as a drive level in brake mode. Recuperation (manual p58)
is only meant with the bench driving the car, as in Coasting.

## Original GUI rules (module_gui.vi, compiled code)

Recovered by rebuilding the VI's data-space layout from TM80/VCTP and labelling
every data-space access in VICD (scratch tools: `dslayout.py`, `annot.py`).
"Confirmed" = traced in code; "likely" = rests on a default value.

| Action | Effect on the write cluster | Conf. |
|---|---|---|
| Recuperation slider changes | `num.rel.recup` := value (negated if reverse); `bool.brake` := `bool.sc` := (value ≠ 0); `num.rel.vel.car` := 0; `bool.fc` := FALSE | C |
| Vehicle power slider changes | `num.rel.vel.car` := value (negated if reverse); `num.rel.recup` := 0; refresh step sets `bool.brake` := (recup ≠ 0) | C |
| Reverse toggled | `num.rel.vel.car` := 0, `num.rel.vel.tb` := 0 | C |
| Coasting on | brake, sc := TRUE; recup 20; vel.tb 65; vel.car 0; fc := FALSE | C (fc: likely) |
| Coasting off | brake, sc := FALSE; recup 0; vel.tb 0 | C |
| Elastic | power and recuperation spring back to 0 | likely |
| Electrolyzer button | 4 V / 0 V | C |
| Reset | every field FALSE / 0 | C |
| Sending | only when the cluster differs from the previous one | C |

Not found in the code: a recuperation time limit (the 4 min is only a manual
warning), any interlock on the test-bench flag, and the controls' disabled
states. Driving profiles (Automatic mode) are spreadsheet files with a brake
column, loaded from `Documents\HyDrive\Experiments\`; none ship with this
install.

## Telemetry record (≥ 47 bytes), little-endian

Parsed by `subvi_interprete-bt-string.vi`. Each field is a `String Subset`
followed by a byte reverse and a type cast. Signed 16-bit values are mV or mA ÷ 1000.

| Bytes | Type | Field | Conf. |
|---|---|---|---|
| 0–1 | u16 | packet index | C |
| 2 / 3 / 4 / 5 | u8 | rev: protocol / BLE fw / energy-mgmt fw / test-stand fw | C |
| 6–12 | – | status: two bytes go through *Number to Boolean Array* (warning/connected flags), error code (enum16: No Error, Electrolyzer s/c, Car motor overload, TB motor overload, …). **Byte 6:** bit0 battery warning, bit1 supply connected, bit2 test bench connected, bit3 electrolyzer connected (confirmed on hardware). **Bytes 7–8:** u16 error code (guess) | C / P |
| 13 | u8 | sample period × 100 ms | C |
| 14–15 | i16 | battery voltage, mV | C |
| 16–19 | i32 | wheel pulse period. rev/s = 1e6 / period / 3; km/h = rev/s × 0.108576 × 3.6; rpm = rev/s × 60 | C (formula plausible on hardware) |
| 20–21 | i16 | supercap voltage, mV (the ×10 guess read 31.5 V on hardware) | C |
| 22–23 | i16 | supercap current, mA; on the wire charging positive, discharging negative. The UI flips it so that delivering is positive, as for the fuel cell. Already offset-free on the wire (raw ≈ 6 at rest; the PC-side Hall formula (V − 3.3/2) × 10 gave a constant −16.44 A) | P (scale) |
| 24–25 | i16 | fuel-cell current, mA, **negative** while the stack delivers (sign confirmed on hardware; the UI flips it) | P (scale) |
| 26–35 | 5 × i16 | fuel-cell cell voltages 1–5; stack voltage = their sum | P |
| 36–39 | 2 × i16 | electrolyzer voltage, current | P |
| 40–41 | ? | unknown | – |
| 42–45 | 2 × i16 | test-bench current, supply voltage | P |
| 46 | u8 | charger state (Idle, Wait, Capture voltage, Check voltage, Charging, Charged) | P |

Supercap energy (Ws) is computed on the PC from the voltage. It is not transmitted.

## Behavioural notes (manual)

- **No link-loss failsafe is documented.** p58 warns the car can move
  uncontrolled if the connection drops. Any client must send STOP on exit and
  should warn loudly on disconnect.
- These require the car on the test bench (p18): electrolyzer, recuperation, e-load.
- Electrolyzer and test-bench motor are mutually exclusive (p40, p55, p73).
- Recuperation must not run longer than **4 min** (p58). It needs the supercap on.
- "Coasting" button = recuperation 20 % + test-bench power 65 % (p50, p58).
- Driving: fuel cell on, then raise vehicle power (p66).

## Why the original link felt unreliable (observations)

- The app polls with GATT read-long, then re-issues writes, all through one
  hand-rolled BGAPI state machine on a serial port. Any lost BGAPI event
  stalls the state machine until a timeout.
- Errors collapse into generic strings ("Read long error", "WriteFailed",
  "ConnectionFailed") with no BGAPI result code.
- The dongle driver and the COM-port number are themselves failure points
  (manual p71–73: re-plug, restart, wait 1 min).
- Laptop power saving drops the link (manual p73).

`hydrive/ble.py` replaces all of this with the OS BLE stack. Every failure maps
to a specific exception class with a fix-it hint.
