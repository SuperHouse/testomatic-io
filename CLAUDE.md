# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

testomatic-io is a Python hardware abstraction layer for the I/O features of
the Testomatic chassis, typically on a Raspberry Pi. The Testomatic hardware
is two distinct physical devices, each with its own top-level facade class:

- **`Chassis`** (`testomatic_io/chassis.py`) — the fixed enclosure: IOMOD I/O
  expander modules behind a TCA9548A I2C multiplexer, the 3.3V/5V/12V power
  rail relays and INA260 sensors, the IOMOD interrupt line, the external
  button, the piezo beeper, and the chassis's own identity EEPROM.
- **`TestModule`** (`testomatic_io/test_module.py`) — a swappable shim that
  plugs into the chassis to interface with a specific Device Under Test.
  Currently just its identity EEPROM; expected to grow per-DUT-type drivers
  over time. Deliberately kept as an independent top-level class (not
  `chassis.test_module`) so it can be split into its own package later
  without restructuring `Chassis`.

Each facade groups its subsystems into sub-namespaces (`chassis.iomod`,
`chassis.power`, `chassis.interrupts`, `chassis.button`, `chassis.beeper`,
`chassis.colour_sensor`, `chassis.hat_eeprom`, `test_module.eeprom`) rather than exposing one flat set
of methods — see `README.md` for the full API.

## Commands

There is no linter or CI configured yet. The tests in `tests/` run on a dev machine with no Raspberry Pi: `tests/conftest.py` stubs every hardware package. The full dependency list does not install on macOS (`rpi-lgpio` needs a Pi), so a dev venv needs only `pytest` and `smbus2`:

```bash
python3.13 -m venv venv && xattr -w com.dropbox.ignored 1 venv
venv/bin/pip install pytest smbus2
venv/bin/python -m pytest
```

```bash
# Editable install for local development (pulls in adafruit-blinka, tca9548a driver, etc.)
pip install -e .

# Or from requirements.txt directly
pip install -r requirements.txt

# Run the example script against real hardware
python examples/testomatic_io_example.py
python examples/testomatic_io_example.py interactive
```

`import testomatic_io` requires actual Raspberry Pi (or other Blinka-supported) hardware — `board`/Adafruit-Blinka does platform detection at import time and raises `NotImplementedError` on unsupported platforms (e.g. a Mac dev machine). When working on this repo without hardware, verify logic by stubbing `sys.modules['board']`, `sys.modules['adafruit_tca9548a']`, `sys.modules['digitalio']`, and `sys.modules['busio']` with fakes before importing `testomatic_io`, rather than trying to run it directly.

## Architecture

### IOMOD subsystem (`chassis.iomod`, an `IOModManager`)

#### Module addressing

Modules are referenced by letter (`'A'`-`'H'`, preferred) or by numeric TCA9548A channel (`0`-`7`); `testomatic_io/iomod/manager.py`'s `_module_index`/`_module_letter` convert between the two, and `IOModManager._validate_module_id` normalizes any call's `module_id` to the numeric form before use. `scan_modules()` returns letters. `detect_type(module_id)` returns the driver `NAME` of the chip fitted at one position, or `None`; it always scans and never uses the driver cache. testomatic-runner compares it with the type that Register expects, so **a driver's `NAME` must be the same as its value in Register's `TestModuleTypeIOMOD.IOMOD_TYPE_CHOICES`**. The current Testomatic chassis has only 7 IOMOD positions (A-G), but this library supports all 8 multiplexer channels on purpose, so that it also works with future chassis designs that have more or fewer positions (Jon, 2026-12-26).

#### Driver abstraction (the core design)

Expander chip support is pluggable so new chip types can be added without touching `IOModManager`:

- `testomatic_io/iomod/drivers/base.py` — `ExpanderDriver`, the interface every chip driver implements: `pin_mode`, `digital_write`/`digital_read`, `toggle`, `analog_read`/`analog_write`, `read_voltage`, `adc_code_to_voltage`, `get_adc_full_scale`, `is_over_range`, `set_adc_range`/`get_adc_range`, `set_adc_buffer`/`get_adc_buffer`, `set_vdd`/`get_vdd`, `set_vref`/`get_vref`, `set_dac_range`/`get_dac_range`, `set_ldac_mode`, `reset`, plus a `probe(i2c_adapter, address)` classmethod used for auto-detection. Operations a chip doesn't support are left unimplemented and raise `NotImplementedError` via the base class.
- `testomatic_io/iomod/drivers/__init__.py` — `DRIVERS`, the ordered list of registered driver classes, and `identify_driver(i2c_adapter, addresses)`, which checks each I2C address found on a module's channel against each driver's `probe()`.
- `testomatic_io/iomod/drivers/ad5593r.py` — `AD5593RDriver`, the reference implementation, at I2C address `0x10`.
- `testomatic_io/iomod/manager.py`'s `IOModManager._get_module()` scans a module's channel (`ChannelI2CAdapter.scan()`), calls `identify_driver()`, and instantiates whichever driver matches — no chip type is ever hardcoded. `scan_modules()` does the same per channel to report which modules are populated.

To add a new chip (e.g. MCP23008, Serial Wombat): write a driver module implementing the subset of `ExpanderDriver` that chip supports, and add its class to `DRIVERS` in `testomatic_io/iomod/drivers/__init__.py`. See `README.md`'s "Adding a New IOMOD Expander Driver" section.

This same shape of problem — "many drivers, auto-detected, chosen per unit" — is expected to recur for `TestModule` as it grows per-DUT-type drivers, likely keyed off an identifier read from the Test Module EEPROM. Not built yet; flagged here as the probable extension point.

#### The AD5593R driver wraps the published `ad5593r` PyPI package

`testomatic_io/iomod/drivers/ad5593r.py` delegates the AD5593R register-level protocol to the `ad5593r` package (`>=0.3.0`, pinned in `pyproject.toml`/`requirements.txt`) instead of reimplementing it in-house, which is how this driver worked until this migration. That was only possible once the package accepted an injectable I2C transport — `AD5593R(device_address, i2c_bus=..., bus_number=1)`, added upstream in the sibling repo `../ad5593r` (source of the PyPI package, at `/Users/jon/src/ad5593r`) — so its `i2c_bus` can be handed `ChannelI2CAdapter` directly and routed through the TCA9548A multiplexer's per-channel addressing. Before that, the published package always opened its own `smbus2.SMBus(bus_number)` scoped to a Linux bus number, with no way to route it through the mux, which is why the earlier in-house implementation (ported from `old/ad5593r/ad5593r_library.py`) existed at all.

The package's `pin_mode(pin, mode)` (added in its own v0.3.0) handles single-pin function configuration; `AD5593RDriver` layers on top of it for the parts the package doesn't expose as a single call — activating the internal Vref and setting ADC/DAC range whenever a pin is configured as `ADC`/`DAC` (see `pin_mode()`), and tracking the chip-wide DAC range itself since the package has no getter for it (see `_dac_range` in `__init__`).

**ADC range and VDD (testomatic-io#9).** The driver also tracks the chip-wide ADC range (`_adc_range`, default 2x, the same as the DAC; before #9 the ADC was always 1x) and the module VDD (`_vdd`, default 3.3V). The Test Pin Carrier Board wiring sets VDD to 3.3V or 5V for each module, and the driver cannot read it, so callers set it with `set_vdd()`. 3.3V is the default because it is safe: a 5V module refuses some readings it could make, but a reading capped at VDD never looks valid. Three things to know:

- The `ad5593r` package's `get_vref()` returns the reference only (2.5V), without the 2x gain. `adc_code_to_voltage()` multiplies by `_adc_range` itself. Before #9, `read_voltage()` used `get_vref()` alone, which was only correct because the ADC was always 1x.
- `get_adc_full_scale()` is `min(vref x range, vdd x (1 - VDD_TOLERANCE))`. `VDD_TOLERANCE` (5%) allows for a real VDD below nominal: the input cannot go above the real VDD, so a capped reading must still count as over range. The 5% is an estimate of regulator tolerance, not a measured value.
- `is_over_range()` also treats the top code (4095) as over range. At 1x the full scale is set by the range, and code 4095 converts to 2.4994V, just below it.

Not yet verified on hardware: the 2x ADC range on a 3.3V and a 5V module, compared with a meter (see #9, "Checks before release").

**ADC buffer (2026-12-26).** `pin_mode(ADC)` also enables the AD5593R ADC input buffer (`GEN_CTRL_REG` bit 8, off after reset) with the package's `enable_adc_buffer()` (in `ad5593r` 0.3.0), which is a read-modify-write and keeps the range bits. `_adc_buffer` defaults to `True`, and `set_adc_buffer()` changes it (for a bench comparison only). Precharge (bit 9) stays off, so the buffer is always powered. Reason: without the buffer each conversion charges 28.9 pF from the pin, with it 5.8 pF (data sheet Rev. H, "Calculating ADC Input Current"), so a voltage divider in front of the pin (register#173, Read Sensed Voltage) can use about 5x larger resistors. Cost: a 0-5 mV dead band at the bottom of the range (Table 2, note 1). Jon approved it on 2026-12-26. The IOMOD-AD5593R v2.0 board (current hardware) has no capacitor on its I/O pins. Not yet verified on hardware: compare a reading through a large divider with the buffer on and off, against a meter.

This same reuse-over-reimplement approach was followed for the two new I2C-based subsystems added in the `testomatic-io` restructure: `power/sensors.py`'s `PowerSensors` wraps the published `adafruit-circuitpython-ina260` package, and `eeprom.py`'s `Cat24C32` wraps the published `adafruit-circuitpython-24lc32` package (the Microchip 24LC32 is pin/protocol-compatible with the CAT24C32 chips actually fitted).

**The AD5593R migration changed real hardware behaviour, not just plumbing — see `old/ad5593r/DIAGNOSIS.md`.** The in-house implementation being replaced had a bug matching that file's hypothesis #4 ("Separate ADC/DAC Range Control... we're setting the wrong one"): it used the *ADC* range bit (bit 5 of the general-control register) for *both* `ADC()` and `DAC()` pin configuration, so `setDACRange()`/asking for 2x Vref on a DAC pin never actually changed DAC output range — it silently touched the ADC range bit instead. The `ad5593r` package correctly uses separate bits (`set_adc_range_2x()` = bit 5, `set_dac_range_2x()` = bit 4), confirmed by cross-checking the exact register/bit math against the old implementation before migrating. `AD5593RDriver.set_dac_range()`/`pin_mode(pin, DAC)` now use the package's `set_dac_range_2x()`, so DAC range control actually works — this should fix the symptom in `DIAGNOSIS.md`, but hasn't yet been re-verified against real hardware. The `setDACRange`/`getDACRange` debug prints that file asked to keep (see the `old/` section below) were removed as part of this fix, since the bug they were instrumented to chase is now understood and addressed rather than open.

#### I2C adapter layer

`ChannelI2CAdapter` in `testomatic_io/iomod/manager.py` wraps a CircuitPython `adafruit_tca9548a` channel object (which exposes `readfrom_into`/`writeto`) to provide the plain `readfrom`/`writeto`/`scan` interface that drivers expect, acquiring/releasing the channel's I2C lock around each call.

#### Shared constants

`testomatic_io/iomod/constants.py` holds `HIGH`/`LOW`/`INPUT`/`OUTPUT`/`ADC`/`DAC`. These live outside `manager.py` specifically so that `testomatic_io/iomod/drivers/*` can import them without a circular import (`manager.py` imports from `drivers`, so `drivers` can't import back from `manager.py`). `testomatic_io/iomod/__init__.py` re-exports them, and the top-level `testomatic_io/__init__.py` re-exports them again for access as `testomatic_io.HIGH`, etc.

### Non-IOMOD chassis subsystems

Unlike IOMODs, these are fixed, known hardware on fixed GPIO pins / I2C addresses for this specific chassis design (not swappable modules behind a mux), so none of them use the driver-plugin/auto-detection pattern above:

- `testomatic_io/pinout.py` — the single canonical map of GPIO pins and I2C addresses for the physical chassis wiring (relays, INA260 addresses, interrupt/button/beeper pins, EEPROM addresses). Change chassis wiring here, not scattered through subsystem modules.
- `testomatic_io/gpio.py` — thin `digitalio.DigitalInOut` setup helpers (`digital_output`/`digital_input`) shared by the relay/button/beeper/interrupt subsystems, plus `open_i2c_bus0()` for the I2C bus 0 connection shared by `Chassis.hat_eeprom` and `TestModule.eeprom`.
- `testomatic_io/power/` — `PowerRails` (GPIO relay control), `PowerSensors` (INA260, direct on I2C bus 1, **not** behind the mux), and `Power` (the `chassis.power` facade combining both per rail — `rail_3v3()`/`read_3v3()` etc., returning a `PowerReading(voltage, current, power)` namedtuple).
- `testomatic_io/interrupts.py` — `Interrupts.is_asserted()` reads the single GPIO pin that all IOMOD interrupts are OR'd onto (external pull-up, active-low). It only reports that *some* module needs servicing; identifying which one is left to the caller, by polling `chassis.iomod`'s modules.
- `testomatic_io/button.py` / `beeper.py` — straightforward GPIO input/output wrappers for the external button and piezo beeper.
- `testomatic_io/colour_sensor.py` — `ColourSensor` (`chassis.colour_sensor`), a VEML3328SL RGB/clear/IR sensor for the `LED_SPECTRAL_READING` Test Step. The exception to "fixed addresses" here: its I2C address and optional mux address/channel come from the Test Suite, so they're per-call `read()` arguments, not `pinout.py` entries. It uses **smbus2 directly** (opened lazily on first read): the sensor's word reads need a repeated start, which `tca9548a` channel objects' separate `writeto`/`readfrom` can't do. Its address `0x10` clashes with the IOMOD AD5593R, so each read zeroes the IOMOD mux (`pinout.IOMOD_MUX_ADDRESS`) first and its own mux after. Register sequence first verified by hand on Tester3 (mux 0x71 ch 0) on 2026-11-18; this module itself not yet run on hardware.
- `testomatic_io/eeprom.py` — `Cat24C32`, shared by both `chassis.hat_eeprom` (0x50) and `test_module.eeprom` (0x51).
- `testomatic_io/i2c_probe.py` — `probe_i2c_device(factory, address, name)`, a shared helper for constructing wrappers around these fixed-address devices without crashing when nothing responds on the bus (unplugged Test Module, sensor not fitted, etc.). CircuitPython device drivers typically probe the bus inside their own `__init__` and raise `ValueError`/`OSError` if absent (see issue #4); this traps that and returns `None` instead, so callers can expose a `present` flag and raise a clear `RuntimeError` from their own read/write methods rather than letting the raw probe exception propagate. Used by `Cat24C32` and `PowerSensors` — reach for it whenever a new fixed I2C device wrapper is added.

### Two I2C buses

Everything except the two EEPROMs lives on I2C bus 1 (`board.I2C()`, the same bus the TCA9548A mux and INA260 sensors are on). Both CAT24C32 EEPROMs are on I2C bus 0 (the Raspberry Pi's dedicated HAT ID EEPROM bus) instead. `Chassis.init()` and `TestModule.init()` both accept an optional pre-built `i2c_bus0=` handle so code using both together can share one bus 0 connection rather than each opening its own; `testomatic_io/gpio.py`'s `open_i2c_bus0()` is the default when none is supplied. Blinka has no `board.SCL0`/`board.SDA0` on Raspberry Pi (that name only exists on unrelated boards like the Pico/FTDI/Radxa); bus 0 is GPIO1/GPIO0 (the `ID_SC`/`ID_SD` pins), which Blinka exposes as `board.D1`/`board.D0` per `i2cPorts` in `adafruit_blinka.microcontroller.bcm2712.pin` -- confirmed by reading Blinka's source, not yet by running on real hardware.

### `old/` directory

`old/ad5593r/` contains earlier, untracked (gitignored) working files, including the pre-refactor `ad5593r_library.py` that `AD5593RDriver` was originally ported from (before migrating to the `ad5593r` package — see above), and `DIAGNOSIS.md` documenting the DAC range bug that migration is believed to have fixed. This directory is not part of the installable package.

### Not yet implemented

Thermal camera capture (MLX90640 over serial, RPi GPIO14/15) is planned but was explicitly deferred out of the initial `testomatic-io` restructure — no stub module exists for it yet.

Removing the remaining Adafruit Blinka dependency (currently just `board.I2C()`/`busio.I2C()` bus opening plus the `adafruit_ina260`/`adafruit_24lc32` device drivers — the IOMOD/mux stack is already Blinka-free) is planned but not started; see [BLINKA_REMOVAL_PLAN.md](BLINKA_REMOVAL_PLAN.md) for the staged plan and rationale (it traces back to the `rpi-lgpio` fix for the `ModuleNotFoundError: No module named 'RPi'` install failure).

### Claude Code memory is shared across machines via a symlink

The user (jon) works on this repo from two machines (a Mac Mini and a MacBook
Pro), swapping between them, with the repo synced by Dropbox. Claude Code's
per-project auto-memory normally lives under `~/.claude/projects/<encoded-repo-path>/memory/`,
which is *not* inside the synced Dropbox tree, so each machine used to build
up its own separate, non-shared memory store for what is really the same
project.

Fixed by relocating the memory directory into the repo's already-gitignored
`.claude/` folder (so it travels with the Dropbox sync but never gets
committed) and symlinking Claude Code's expected location to it:

```bash
# One-time setup already done on the machine at /Users/jon/Dropbox/src/testomatic-io:
mv ~/.claude/projects/-Users-jon-Dropbox-src-testomatic-io/memory .claude/memory
ln -s "$(pwd)/.claude/memory" ~/.claude/projects/-Users-jon-Dropbox-src-testomatic-io/memory
```

**To do on the other machine**, once this repo is synced there too: back up or
merge that machine's existing `~/.claude/projects/<its-encoded-repo-path>/memory/`
if it has content worth keeping (it won't, if this is done soon after the
first-machine setup), then remove it and symlink it to this same
`.claude/memory` folder, e.g.:

```bash
rm -rf ~/.claude/projects/<its-encoded-repo-path>/memory
ln -s "$(pwd)/.claude/memory" ~/.claude/projects/<its-encoded-repo-path>/memory
```

`<its-encoded-repo-path>` is the absolute path to this repo on that machine
with `/` replaced by `-` (matching whatever directory Claude Code already
created under `~/.claude/projects/` for this repo there). Once both machines
symlink to the same `.claude/memory`, memory files read/written by Claude
Code are the same physical files on both, kept in sync by Dropbox like any
other file in this folder. This assumes the two machines aren't running
Claude Code sessions on this repo at the same moment — concurrent writes
from both at once could race.
