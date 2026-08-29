# Blinka Removal Plan

Status: Not started — planning only, written 2026-08-29. Not yet scheduled; revisit when there's
time for a focused session including real-hardware verification (see Risks below).

## Motivation

Installing on a fresh Raspberry Pi OS (Bookworm or later) failed with
`ModuleNotFoundError: No module named 'RPi'`, several stack frames deep inside `adafruit_blinka`.
The real problem: `testomatic_io` deliberately avoids Blinka's `digitalio` for pin control (it uses
`gpiod` instead, specifically to dodge the RPi.GPIO/lgpio versioning mess across Pi 3/4/5) — but
still depends on Blinka for I2C, and merely `import board` triggers Blinka's full platform/pin
detection regardless of which subsystem is actually wanted. `rpi-lgpio` was added as a dependency
to fix the immediate symptom (see `pyproject.toml`/`README.md`), but that's a patch over the
underlying issue, not a fix for it — a future Pi OS/kernel change could break the pin-detection
path again in a different way. Removing Blinka entirely removes the whole dependency chain
permanently, and leaves one consistent low-level stack: `gpiod` for pins, `smbus2` for I2C, no
CircuitPython/Blinka layer at all.

## Current Blinka usage (as of the rpi-lgpio fix, 2026-08-29)

Only four call sites in the whole package:

| File | Use |
|---|---|
| `chassis.py` | `i2c_bus = board.I2C()` — default bus 1 handle |
| `power/sensors.py` | `board.I2C()` (default bus 1) + `adafruit_ina260` (INA260 driver) |
| `eeprom.py` | `adafruit_24lc32.EEPROM_I2C` (CAT24C32 EEPROM driver) |
| `iomod/manager.py` | `board.I2C()` — default bus 1 handle |
| `gpio.py` | `busio.I2C(scl, sda)` via `board.D1`/`board.D0` — opens bus 0 (HAT EEPROM bus) |

**Confirmed independent already:** `tca9548a`, `ad5593r`, and `mcp23008` (checked against their
PyPI metadata) depend only on `smbus2`, not Blinka — they already accept either a bus number or an
injectable transport object. The IOMOD/mux stack needs nothing from Blinka today; `board`/`busio`
only appear because `testomatic_io`'s own code uses `board.I2C()` to hand those packages a bus
object, when a bus number or a plain `smbus2.SMBus` would do just as well.

So the real remaining dependency is narrower than "remove Blinka" sounds: two small device drivers
(INA260, 24LC32) plus bus-opening glue.

## Staged plan

- [ ] **Phase 1 — Replace bus opening.** Swap `board.I2C()` (bus 1) and `busio.I2C()` (bus 0, in
      `gpio.py`'s `open_i2c_bus0()`) for `smbus2.SMBus(1)` / `smbus2.SMBus(0)` directly, in
      `chassis.py`, `power/sensors.py`, `iomod/manager.py`, `gpio.py`. Raspberry Pi bus numbers are
      fixed and well-known, so Blinka's board-pin-name indirection (`board.D1`/`board.D0` standing
      in for "bus 0") buys nothing here. Verify the IOMOD/mux chain (`ChannelI2CAdapter` in
      `iomod/manager.py`, wrapping the `tca9548a` package) still works against a raw `SMBus` object
      instead of a Blinka bus — may need a small adapter update since it's already downstream of a
      smbus2-based package, but confirm rather than assume.
- [ ] **Phase 2 — Replace the INA260 driver.** Write a small driver against `smbus2`, reading the
      INA260's public register map (bus voltage/current/power) directly, replacing
      `adafruit_ina260`. Verify against real hardware that voltage/current/power readings for all
      three rails (3.3V/5V/12V) match the previous Blinka-backed values — this is a
      real-hardware-sensitive path (see Risks).
- [ ] **Phase 3 — Replace the 24LC32 EEPROM driver.** Write a small driver against `smbus2` for the
      CAT24C32's standard I2C EEPROM protocol (2-byte memory address, page read/write), replacing
      `adafruit_24lc32.EEPROM_I2C`. Verify round-trip read/write against both the chassis and Test
      Module identity EEPROMs on real hardware.
- [ ] **Phase 4 — Drop the dependencies.** Remove `adafruit-blinka`, `adafruit-circuitpython-ina260`,
      `adafruit-circuitpython-24lc32`, and `rpi-lgpio` from `pyproject.toml`/`requirements.txt` (once
      nothing imports `board`/`busio` any more, `rpi-lgpio` has nothing left to fix). Add `smbus2` as
      an explicit direct dependency (currently only pulled in transitively via `ad5593r`/`mcp23008`/
      `tca9548a`). Bump the package version.
- [ ] **Phase 5 — Update docs and tests.** Update `CLAUDE.md`/`README.md`: the "Two I2C buses"
      section's `board.SCL0`/`board.SDA0` explanation goes away (bus numbers are used directly now),
      and the rpi-lgpio troubleshooting paragraph added for the original bug becomes irrelevant.
      Update the testing-without-hardware approach (`CLAUDE.md`'s note on stubbing `board`,
      `adafruit_tca9548a`, `digitalio`, `busio`) — likely much simpler once nothing needs
      platform-detection stubbing, just an in-memory fake `smbus2`-shaped bus.

## Risks / testing notes

- INA260 and 24LC32 are both real-hardware-sensitive paths — one affects power-rail measurement,
  the other affects chassis/Test-Module identity data. Validate each phase directly against the
  tester chassis before merging, not just against fakes.
- Confirm the INA260 register map/scaling factors precisely (from the datasheet) rather than
  inferring them from `adafruit_ina260`'s behaviour secondhand.
- After Phase 1, double-check the mux/IOMOD chain still gets a correctly-behaved per-channel
  adapter — `ChannelI2CAdapter`/`BlinkaI2CAdapter` in `iomod/manager.py` may need a small update now
  that a Blinka bus is no longer what it wraps.

## Payoff

Removes the `RPi.GPIO`/`rpi-lgpio` dependency chain entirely — the root cause of the install
failure this plan follows from — since nothing left imports `board` and triggers Blinka's
platform/pin detection. Leaves one consistent, Pi-native low-level stack: `gpiod` for pins,
`smbus2` for I2C, no CircuitPython/Blinka layer anywhere in the dependency tree.
