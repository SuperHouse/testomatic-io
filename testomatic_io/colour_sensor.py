"""
VEML3328SL RGB/clear/IR colour sensor, used to check a Device Under Test's
LEDs (the LED_SPECTRAL_READING Test Step).

Unlike the chassis's other fixed I2C devices, where the sensor sits is
per-Test-Suite configuration, not chassis wiring: each read is given the
sensor's I2C address plus an optional TCA9548A mux address/channel on I2C
bus 1. Register map from the VEML3328SL datasheet (Testomatic repo,
ColourSensor/veml3328sl.pdf). This sequence was first verified by hand on
Tester3 (mux 0x71, channel 0, sensor 0x10).

Talks to the bus through smbus2 directly, not Blinka or the `tca9548a`
package's channel objects: the sensor's "read word" needs a repeated start
between the register write and the data read (datasheet Fig. 7), which
smbus2's read_word_data() does and a separate writeto()/readfrom() pair
does not. Also in line with BLINKA_REMOVAL_PLAN.md.

The VEML3328SL's fixed address 0x10 is the same as the AD5593R expanders
on the IOMODs. The IOMOD mux keeps whichever channel was used last, so an
AD5593R can still be connected to the bus. Each read therefore disconnects
every IOMOD channel before selecting the sensor's own mux channel, then
disconnects that channel again afterwards. Every IOMOD operation reselects
its own channel first (see iomod/manager.py), so this is safe for them.
"""

import time
from collections import namedtuple

import smbus2

from . import pinout

ColourReading = namedtuple("ColourReading", ["clear", "red", "green", "blue", "ir", "lux"])

DEFAULT_ADDRESS = 0x10
DEVICE_ID = 0x28

# Command codes (datasheet table 1 and table 2)
_REG_CONF = 0x00
_REG_CLEAR = 0x04
_REG_RED = 0x05
_REG_GREEN = 0x06
_REG_BLUE = 0x07
_REG_IR = 0x08
_REG_ID = 0x0C

# CONF register: SD1 (bit 15) and SD0 (bit 0) both set = shutdown, both clear = on.
_CONF_SHUTDOWN = 0x8001
# IT field (bits 5:4) codes for each integration time in ms. Gain x1, DG x1,
# high sensitivity, auto mode -- the configuration verified on Tester3.
_INTEGRATION_CODES = {50: 0b00, 100: 0b01, 200: 0b10, 400: 0b11}

# Datasheet: G channel sensitivity is 0.003 lx/count at IT = 100 ms, gain x1
# (5000 K white LED). Scales inversely with integration time.
_LUX_PER_COUNT_AT_100MS = 0.003

# Wait after power-on before reading. In auto mode the first result is ready
# after one integration period; 2.5x gives margin (250 ms at 100 ms was
# verified on Tester3).
_SETTLE_FACTOR = 2.5


class ColourSensor:
    """Reads a VEML3328SL colour sensor, optionally behind a TCA9548A mux"""

    def __init__(self):
        self._bus = None
        self._bus_number = 1

    def init(self, bus=None, bus_number=1):
        """
        Args:
            bus: Optional smbus2.SMBus-shaped object (write_byte,
                read_word_data, write_word_data). If None, an
                smbus2.SMBus(bus_number) is opened on first read, so a
                chassis without a colour sensor never touches the bus.
            bus_number: Linux I2C bus number, used only when bus is None.
        """
        self._bus = bus
        self._bus_number = bus_number

    def _get_bus(self):
        if self._bus is None:
            self._bus = smbus2.SMBus(self._bus_number)
        return self._bus

    def read(self, i2c_addr=DEFAULT_ADDRESS, mux_addr=None, mux_chan=None, integration_ms=100):
        """
        Power the sensor on, take one reading, and shut it down again.

        Args:
            i2c_addr: Sensor I2C address (the VEML3328SL is always 0x10).
            mux_addr: TCA9548A address the sensor sits behind, or None if
                it's directly on the bus.
            mux_chan: Mux channel 0-7. Required when mux_addr is given.
            integration_ms: 50, 100, 200 or 400. Longer = more counts per
                unit of light; lower it if a channel reads 65535 (saturated).

        Returns a ColourReading(clear, red, green, blue, ir, lux): raw 16-bit
        counts per channel, plus lux estimated from the green channel (only
        approximate for anything other than a white LED).

        Raises RuntimeError if the sensor doesn't respond or reports the
        wrong device ID.
        """
        if integration_ms not in _INTEGRATION_CODES:
            raise ValueError(
                f"Invalid integration_ms {integration_ms}. Must be one of {sorted(_INTEGRATION_CODES)}."
            )
        if mux_addr is not None and not (mux_chan is not None and 0 <= mux_chan <= 7):
            raise ValueError(f"mux_chan must be 0-7 when mux_addr is given, got {mux_chan!r}")

        where = f"0x{i2c_addr:02x}" + (
            f" (mux 0x{mux_addr:02x} channel {mux_chan})" if mux_addr is not None else ""
        )
        bus = self._get_bus()

        try:
            self._route(bus, mux_addr, mux_chan)
            try:
                device_id = bus.read_word_data(i2c_addr, _REG_ID) & 0xFF
                if device_id != DEVICE_ID:
                    raise RuntimeError(
                        f"Device at {where} is not a VEML3328SL "
                        f"(ID 0x{device_id:02x}, expected 0x{DEVICE_ID:02x})"
                    )
                conf = _INTEGRATION_CODES[integration_ms] << 4
                bus.write_word_data(i2c_addr, _REG_CONF, conf)
                time.sleep(integration_ms / 1000 * _SETTLE_FACTOR)
                clear, red, green, blue, ir = (
                    bus.read_word_data(i2c_addr, reg)
                    for reg in (_REG_CLEAR, _REG_RED, _REG_GREEN, _REG_BLUE, _REG_IR)
                )
                bus.write_word_data(i2c_addr, _REG_CONF, _CONF_SHUTDOWN)
            finally:
                if mux_addr is not None:
                    bus.write_byte(mux_addr, 0x00)
        except OSError as e:
            raise RuntimeError(f"No VEML3328SL colour sensor responding at {where}: {e}") from e

        lux = green * _LUX_PER_COUNT_AT_100MS * (100 / integration_ms)
        return ColourReading(clear, red, green, blue, ir, lux)

    @staticmethod
    def _route(bus, mux_addr, mux_chan):
        # Disconnect every IOMOD channel so no AD5593R (also 0x10) is on the
        # bus. Skipped when the sensor is itself behind the IOMOD mux, since
        # selecting its channel below replaces the whole channel mask anyway.
        if mux_addr != pinout.IOMOD_MUX_ADDRESS:
            bus.write_byte(pinout.IOMOD_MUX_ADDRESS, 0x00)
        if mux_addr is not None:
            bus.write_byte(mux_addr, 1 << mux_chan)
