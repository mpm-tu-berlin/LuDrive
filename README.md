# hydrive-py

A cross-platform replacement for the Windows-only **HyDrive Control Suite**
(Heliocentris HyDrive Electric Vehicle Trainer). It uses the operating
system's Bluetooth through [bleak](https://github.com/hbldh/bleak), so it
needs no BLED112 dongle, no LabVIEW and no Windows.

- `hydrive/`: protocol and BLE client library ([PROTOCOL.md](PROTOCOL.md))
- `hydrive_ui/`: the control suite, a FastAPI backend with a browser UI
- `demo_motor.py`: command-line demo and diagnostics

> **Status:** the command format is confirmed from the original binary. First
> hardware test (2026-12-08): driving, reverse, speed, rpm and the status flags
> work. Fuel-cell and supercap current and supercap voltage were corrected.
> Recuperation now follows the original's rules. The remaining analog fields are
> still provisional.

## Control suite (web UI)

```sh
uv run hydrive-ui --sim        # try it without hardware (simulated car)
uv run hydrive-ui              # real car; opens http://localhost:8765/
```

Click **Connect…**, scan, and pick the car. On macOS, pass the characteristic
UUIDs found with `discover` (see below):
`uv run hydrive-ui --write-uuid <UUID> --read-uuid <UUID>`.

The UI follows the original:
- tabs: Control, Energy flow, Live plots, Electrolyzer, Fuel cell, Supercap, Log
- energy controls on the left and a status bar at the bottom
- DE/EN switching

The Electrolyzer and Fuel cell tabs also draw the U–I and polarisation curves
live while you change the setpoints.

**Data acquisition** writes CSV files with the original's columns to
`~/Documents/HyDrive/Save/HyDrive-Measurement_YY-MM-DD_hhmmss.csv`. In German
the file uses `;` and decimal commas, as Excel expects. Change the folder with
`--data-dir`.

### Safety behaviour

The car has no link-loss failsafe, so the backend handles safety:

- **One radio task.** A single task does all BLE traffic. The current command
  is re-sent every 0.5 s.
- **Dead-man switch.** The browser in control sends heartbeats. If they stop
  for 2 s, motion and the electrolyzer are stopped (`--deadman`). The same
  happens when the tab is closed, the laptop sleeps or the network drops.
- **STOP** (or **Esc**) switches everything off and works from every browser,
  even view-only ones.
- **Link loss.** The UI reconnects automatically and first sends a
  motion-stopped command. The car keeps its last command while the link is
  down, so keep the power switch within reach.
- **Rules of the original software** (recovered from its compiled GUI code):
  - vehicle power and recuperation exclude each other: moving one slider sets
    the other to 0; the brake flag is "recuperation ratio ≠ 0"
  - setting a recuperation ratio switches the supercap on and the fuel cell
    off; ratio 0 switches the supercap off again
  - reverse negates power and recuperation; changing gear zeroes vehicle and
    bench power
  - Coasting = recuperation 20 % + bench power 65 %, supercap on, fuel cell off;
    off again = recuperation 0, bench 0, supercap off
  - Elastic springs both the power and the recuperation slider back to 0
  - the electrolyzer button sets 4 V and switches off after 3 min
- **Added from the manual** (not in the original's code):
  - the electrolyzer and the test-bench motor are mutually exclusive
  - recuperation stops after 4 min (the manual warns about motor damage)
  - limits: power 0–99 %, e-load 0–1 A, electrolyzer 0–4 V, fan 0–616 cm³/s
- **Test-bench advice** (reverse only off the bench; electrolyzer, e-load and
  recuperation only on it) is a warning, not a block, as in the original.
- **One controller at a time.** Only one browser controls the car; others are
  view-only and can click **Take control**. By default the server listens only
  on this computer. `--host 0.0.0.0` exposes it on the network, e.g. for a
  tablet.

### Assumptions to check on the real car

- **Recuperation off the bench:** with the brake flag set and nothing turning
  the wheels, the car motor runs at roughly ratio × 0.6. The original software
  behaves the same way; the manual only uses recuperation on the bench.
- **Confirmed:** reverse gear as negative drive power, speed and rpm, the
  status flags (byte 6), supercap voltage in mV. Current signs: fuel cell
  delivering = positive (inverted on the wire); supercap the same way,
  discharging = positive and charging = negative (also inverted on the wire).
- **Still provisional:** the error code and the remaining analog fields. See
  PROTOCOL.md; all of them are mapped in `hydrive/measurements.py`.

## Single-file executable

For classroom PCs there is one executable per platform, with no Python and no
installation needed. It opens a console window that shows the log, and opens
the UI in the default browser. Closing the console stops the server. Options
work as above, e.g. `hydrive-ui-windows-x64.exe --sim`.

Download them from the [releases](https://github.com/mpm-tu-berlin/LuDrive/releases).

**CI** (`.github/workflows/build.yml`) runs on every push to `main` and every
pull request, on Windows x64, Linux x64 (glibc 2.35+), macOS arm64 and macOS
Intel. Each runner runs the unit tests, builds the executable and then
smoke-tests the built file (`packaging/smoke_test.py`): it starts the
executable with `--sim`, loads the page, connects to the simulated car, drives
it and presses STOP.

**Releases** (`.github/workflows/release.yml`): bump `__version__` in
`hydrive_ui/__init__.py`, commit, then tag and push:

```sh
git tag v0.3.0 && git push origin main v0.3.0
```

The release reuses the executables of the `main` build of the tagged commit
(it waits for that build if it is still running), so nothing is built twice.
It builds them itself only when there is no such build or its artifacts have
expired. A tag that does not match `__version__` fails the release.

To build one locally on the current OS:

```sh
uv run --with pyinstaller==6.22.3 pyinstaller --clean --noconfirm packaging/hydrive.spec
# -> dist/hydrive-ui (dist/hydrive-ui.exe on Windows)
uv run python packaging/smoke_test.py dist/hydrive-ui   # end-to-end check
```

The executables are not code-signed, so the first start needs one extra click:
- **Windows:** SmartScreen says "Windows protected your PC": More info → Run
  anyway.
- **macOS:** after a download, Gatekeeper blocks the file. Allow it in System
  Settings → Privacy & Security → Open Anyway, or run
  `xattr -d com.apple.quarantine hydrive-ui-macos-arm64`. Start it from
  Terminal, which also asks for Bluetooth permission.
- **Linux:** unpack the `.tar.gz` and run `./hydrive-ui-linux-x64`. The user
  needs access to BlueZ.

## Setup

```sh
uv sync            # creates .venv (bleak, fastapi, uvicorn; pytest in the dev group)
uv run pytest      # unit tests incl. UI backend against the simulator, no hardware needed
```

## First run: identify the car

```sh
uv run demo_motor.py discover
```

`discover` lists nearby BLE devices and dumps the car's GATT table. The car advertises
as **`EtudeCar`**. With several cars in the room, choose one by address (see below). It marks
the characteristics at ATT handles `0x000F` (command) and `0x0012` (telemetry).

On macOS the ATT handles are hidden. Read the two UUIDs from a dump made on
Linux or Windows, or recognise them from the dump: the command characteristic
is writable, and the telemetry characteristic is readable with a value of at
least 47 bytes. Then pass them explicitly:

```sh
uv run demo_motor.py cycle --address <ADDR> --write-uuid <UUID> --read-uuid <UUID>
```

`--address` takes any of these forms:
- a MAC (`00:07:80:7F:03:73`)
- the old HyDrive UI notation (`73037F800700`, the same bytes reversed)
- on macOS, the UUID that `discover` shows

macOS hides hardware addresses, so the old-UI ID can't be used there. Pick the
car by name or RSSI instead. On Linux and Windows, `discover` shows the old-UI
ID next to each device, and marks Bluegiga MACs (`00:07:80:…`) as likely cars.

## Motor on/off demo

> ⚠️ Put the car on the test bench, or lift its drive wheels. Keep the car's
> power switch within reach. If the BLE link drops, the car **keeps its last
> command** (there is no documented failsafe).

```sh
uv run demo_motor.py cycle --dry-run         # print the packets, no hardware
uv run demo_motor.py cycle                   # 30 % <-> 0 % every 2 s until Ctrl+C
uv run demo_motor.py cycle --power 50 --period 2 --cycles 5 --source fc
```

- `--source fc|sc|both|none`: which power source to enable. The default is the
  fuel cell, following the manual's driving procedure.
- Power is capped at 99 %.
- The current command is re-sent every 0.5 s.
- On Ctrl+C, an error or `--cycles` finishing, the demo sends the all-off
  command (with retries).

## Telemetry

```sh
uv run demo_motor.py monitor -v              # decoded + raw hex + provisional fields
```

Please send me some `monitor -v` output captured while the motor runs. With
it I can confirm the provisional telemetry fields.

## Licence

MIT, see [LICENSE](LICENSE). The vendored Apache ECharts is Apache-2.0.
