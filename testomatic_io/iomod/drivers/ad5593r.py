"""
AD5593R driver

Wraps the published `ad5593r` PyPI package (>=0.3.0) rather than
reimplementing the AD5593R register protocol in-house. Earlier versions of
that package always opened their own smbus2 connection scoped to a Linux
bus number, with no way to accept an external transport, so it couldn't be
routed through the TCA9548A multiplexer's per-channel addressing. As of
ad5593r 0.2.0 it accepts an injectable `i2c_bus` exposing
writeto(address, buffer)/readfrom(address, length) -- exactly what a
tca9548a.TCA9548AChannel (see testomatic_io/iomod/manager.py) provides --
so it's passed straight through here.

Original by Tristan Muller for MicroPython (https://101robotics.com), then
ported to an in-house Python 3 implementation by Jonathan Oxer; this driver
now delegates that protocol work to the ad5593r package instead.
"""

import time  # For the post-reset recovery delay

from ad5593r import AD5593R, PinMode

from ..constants import INPUT, OUTPUT, ADC, DAC
from .base import ExpanderDriver

#: I2C address the AD5593R responds at on IOMOD hardware
DEFAULT_ADDRESS = 0x10

#: The ADC is 12-bit: codes 0-4095, and a code is a fraction of 4096.
ADC_CODES = 4096

#: The internal reference voltage. This driver always uses it.
INTERNAL_VREF = 2.5

#: IOMOD VDD values that the Test Pin Carrier Board wiring can select.
VDD_CHOICES = (3.3, 5.0)

#: VDD to assume until a caller sets the real value (testomatic-io#9). This is
#: the lower of the two choices, so the full scale is never overstated: a
#: 5 V module refuses some readings it could make, but a reading capped at
#: VDD never looks valid.
DEFAULT_VDD = 3.3

#: Allowance for the real VDD being lower than its nominal value (regulator
#: tolerance). An input cannot go above the real VDD, so a reading capped at
#: a VDD of, say, 4.85 V must still count as over range on a "5 V" module.
#: The usable full scale is therefore VDD * (1 - VDD_TOLERANCE).
VDD_TOLERANCE = 0.05

_PIN_MODES = {
    INPUT: PinMode.INPUT,
    OUTPUT: PinMode.OUTPUT,
}


class AD5593RDriver(ExpanderDriver):
    """ExpanderDriver adapter around the published ad5593r package"""

    NAME = "AD5593R"
    ADDRESSES = (DEFAULT_ADDRESS,)

    @classmethod
    def probe(cls, i2c_adapter, address):
        return address in cls.ADDRESSES

    def __init__(self, i2c_adapter, address=DEFAULT_ADDRESS):
        self._chip = AD5593R(address, i2c_bus=i2c_adapter)
        # DAC range is a chip-wide setting (not per-pin); tracked here so
        # get_dac_range() can report it back and pin_mode(DAC) can reapply
        # it without needing a package-level getter.
        self._dac_range = 2  # 2x Vref, matching this driver's historical default
        # ADC range is also chip-wide (one bit in the general control
        # register, separate from the DAC bit). 2x Vref is the default, the
        # same as the DAC (testomatic-io#9). Before that issue the ADC was
        # always 1x.
        self._adc_range = 2
        # VDD is set by the Test Pin Carrier Board wiring, which this driver
        # cannot read. A caller sets it with set_vdd(); until then the safe
        # value is assumed. See DEFAULT_VDD.
        self._vdd = DEFAULT_VDD
        # The ADC buffer is also chip-wide (GEN_CTRL_REG bit 8, ADC_BUF_EN).
        # It is off after reset. On by default: without it, each conversion
        # charges 28.9 pF from the pin; with it, 5.8 pF (data sheet Rev. H,
        # "Calculating ADC Input Current"). That lets a voltage divider in
        # front of the pin use about 5x larger resistors (register#173). The
        # cost is a dead band of 0-5 mV at the bottom of the range (data
        # sheet Table 2, note 1). Precharge (bit 9) stays off, so the buffer
        # is always powered while it is enabled.
        self._adc_buffer = True

    def pin_mode(self, pin, mode):
        if mode == ADC:
            self._chip.pin_mode(pin, PinMode.ADC)
            self._chip.set_external_reference(False, INTERNAL_VREF)  # ensure internal Vref is active
            self._chip.set_adc_range_2x(self._adc_range == 2)
            self._chip.enable_adc_buffer(self._adc_buffer)
        elif mode == DAC:
            self._chip.pin_mode(pin, PinMode.DAC)
            self._chip.set_external_reference(False, INTERNAL_VREF)  # ensure internal Vref is active
            self._chip.set_dac_range_2x(self._dac_range == 2)
        elif mode in _PIN_MODES:
            self._chip.pin_mode(pin, _PIN_MODES[mode])
        else:
            raise ValueError(f"Invalid pin mode {mode}. Use INPUT, OUTPUT, ADC, or DAC.")

    def digital_write(self, pin, value):
        self._chip.pin_mode(pin, PinMode.OUTPUT)
        self._chip.digital_write(pin, value)

    def digital_read(self, pin):
        self._chip.pin_mode(pin, PinMode.INPUT)
        return self._chip.digital_read(pin)

    def toggle(self, pin):
        self._chip.pin_mode(pin, PinMode.OUTPUT)
        current = self._chip.digital_read(pin)
        self._chip.digital_write(pin, 0 if current else 1)

    def analog_read(self, pin, average=1):
        self.pin_mode(pin, ADC)
        values = [self._chip.analog_read(pin) for _ in range(max(1, average))]
        return int(sum(values) / len(values))

    def analog_write(self, pin, value):
        # Caller is expected to have already configured the pin as DAC via
        # pin_mode(), matching this driver's long-standing behaviour.
        self._chip.analog_write(pin, value)

    def read_voltage(self, pin, average=1):
        return self.adc_code_to_voltage(self.analog_read(pin, average))

    def adc_code_to_voltage(self, value):
        # The ad5593r package's get_vref() returns the reference voltage
        # only: it does not include the 2x ADC gain. Before testomatic-io#9
        # this method used get_vref() alone, which was only correct because
        # the ADC was always 1x.
        return (value / ADC_CODES) * self._chip.get_vref() * self._adc_range

    def get_adc_full_scale(self):
        # The input cannot go above VDD, so at 2x with a 3.3 V VDD the
        # usable full scale is set by VDD, not by 2 x Vref.
        return min(self._chip.get_vref() * self._adc_range, self._vdd * (1 - VDD_TOLERANCE))

    def is_over_range(self, value):
        # A code at or above the usable full scale may be a capped reading.
        # At 2x with a 3.3 V VDD the usable full scale is 3.135 V (code
        # 2569), not code 4095, so a check for 4095 alone does not find it.
        # The top code is also always over range: when the range (not VDD)
        # sets the full scale, code 4095 converts to just below it (2.4994 V
        # at 1x), so the voltage test alone would never find a capped
        # reading.
        return value >= ADC_CODES - 1 or self.adc_code_to_voltage(value) >= self.get_adc_full_scale()

    def get_adc_range(self):
        return self._adc_range

    def set_adc_range(self, range):
        if range not in (1, 2):
            raise ValueError(f"Invalid ADC range {range}. Use 1 (1x Vref) or 2 (2x Vref).")
        self._adc_range = range
        self._chip.set_adc_range_2x(range == 2)

    def get_adc_buffer(self):
        return self._adc_buffer

    def set_adc_buffer(self, enabled):
        self._adc_buffer = bool(enabled)
        self._chip.enable_adc_buffer(self._adc_buffer)

    def get_vdd(self):
        return self._vdd

    def set_vdd(self, vdd):
        if vdd not in VDD_CHOICES:
            raise ValueError(f"Invalid VDD {vdd}. Use one of {VDD_CHOICES}.")
        self._vdd = vdd

    def set_vref(self, activate):
        # AD5593R hardware here only ever uses the internal 2.5V reference;
        # "activate" selects it, "deactivate" switches to (unconfigured)
        # external reference -- there's no voltage to supply for that case.
        self._chip.set_external_reference(not activate, INTERNAL_VREF)

    def get_vref(self):
        return self._chip.get_vref()

    def get_dac_range(self):
        return self._dac_range

    def set_dac_range(self, range):
        self._dac_range = range
        self._chip.set_dac_range_2x(range == 2)

    def set_ldac_mode(self, mode):
        self._chip.set_ldac_mode(mode)

    def reset(self):
        self._chip.reset()
        time.sleep(0.1)  # Datasheet-recommended delay for the device to recover
