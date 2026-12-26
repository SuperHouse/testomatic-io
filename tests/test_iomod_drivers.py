"""
Driver auto-detection, and AD5593R/MCP23008 register-level behaviour.

The ADC/DAC range tests guard the bug documented in
old/ad5593r/DIAGNOSIS.md: the in-house implementation this driver replaced
used the *ADC* range bit for both ADC() and DAC() pin configuration, so
DAC range control silently did nothing. The published `ad5593r` package
(and this driver) use separate set_adc_range_2x()/set_dac_range_2x() calls
-- these tests fail loudly if that ever regresses.

The MCP23008 tests guard issue #8's requirement that analog operations
fail gracefully on a digital-only chip, rather than misbehaving silently.
"""

import pytest

from testomatic_io.iomod.constants import ADC, DAC, INPUT, OUTPUT
from testomatic_io.iomod.drivers import identify_driver
from testomatic_io.iomod.drivers.ad5593r import AD5593RDriver, DEFAULT_ADDRESS as AD5593R_ADDRESS
from testomatic_io.iomod.drivers.mcp23008 import MCP23008Driver, DEFAULT_ADDRESS as MCP23008_ADDRESS


def test_identify_driver_matches_ad5593r_address():
    driver_cls, address = identify_driver(i2c_adapter=None, addresses=[AD5593R_ADDRESS])
    assert driver_cls is AD5593RDriver
    assert address == AD5593R_ADDRESS


def test_identify_driver_returns_none_for_unmatched_address():
    driver_cls, address = identify_driver(i2c_adapter=None, addresses=[0x77])
    assert driver_cls is None
    assert address is None


def test_identify_driver_checks_every_scanned_address():
    driver_cls, address = identify_driver(
        i2c_adapter=None, addresses=[0x77, AD5593R_ADDRESS]
    )
    assert driver_cls is AD5593RDriver
    assert address == AD5593R_ADDRESS


def test_dac_pin_mode_sets_dac_range_not_adc_range():
    driver = AD5593RDriver(i2c_adapter=None)

    driver.pin_mode(3, DAC)

    driver._chip.set_dac_range_2x.assert_called_once()
    driver._chip.set_adc_range_2x.assert_not_called()


def test_adc_pin_mode_sets_adc_range_not_dac_range():
    driver = AD5593RDriver(i2c_adapter=None)

    driver.pin_mode(3, ADC)

    driver._chip.set_adc_range_2x.assert_called_once()
    driver._chip.set_dac_range_2x.assert_not_called()


def test_adc_pin_mode_enables_the_adc_buffer_by_default():
    driver = AD5593RDriver(i2c_adapter=None)

    driver.pin_mode(3, ADC)

    assert driver.get_adc_buffer() is True
    driver._chip.enable_adc_buffer.assert_called_once_with(True)
    driver._chip.enable_adc_buffer_pre_charge.assert_not_called()


def test_dac_and_digital_pin_modes_leave_the_adc_buffer_alone():
    driver = AD5593RDriver(i2c_adapter=None)

    driver.pin_mode(3, DAC)
    driver.pin_mode(4, INPUT)

    driver._chip.enable_adc_buffer.assert_not_called()


def test_set_adc_buffer_writes_the_chip_and_is_reapplied_in_adc_mode():
    driver = AD5593RDriver(i2c_adapter=None)

    driver.set_adc_buffer(False)
    driver._chip.enable_adc_buffer.assert_called_once_with(False)
    driver._chip.enable_adc_buffer.reset_mock()

    driver.analog_read(3)

    assert driver.get_adc_buffer() is False
    driver._chip.enable_adc_buffer.assert_called_once_with(False)


def test_mcp23008_has_no_adc_buffer_setting():
    driver = MCP23008Driver(i2c_adapter=None)

    with pytest.raises(NotImplementedError):
        driver.set_adc_buffer(True)


# ---- ADC range and VDD (testomatic-io#9) ----


def _ad5593r(adc_range=None, vdd=None):
    """An AD5593RDriver whose fake chip reports the internal 2.5V Vref, as
    the real ad5593r package does for both ADC ranges."""
    driver = AD5593RDriver(i2c_adapter=None)
    driver._chip.get_vref.return_value = 2.5
    if adc_range is not None:
        driver.set_adc_range(adc_range)
    if vdd is not None:
        driver.set_vdd(vdd)
    return driver


def test_adc_defaults_to_2x_range_and_3v3_vdd():
    driver = _ad5593r()

    assert driver.get_adc_range() == 2
    assert driver.get_vdd() == 3.3


def test_adc_pin_mode_applies_2x_range_by_default():
    driver = _ad5593r()

    driver.pin_mode(3, ADC)

    driver._chip.set_adc_range_2x.assert_called_once_with(True)


def test_adc_pin_mode_applies_1x_range_when_set():
    driver = _ad5593r(adc_range=1)
    driver._chip.set_adc_range_2x.reset_mock()

    driver.pin_mode(3, ADC)

    driver._chip.set_adc_range_2x.assert_called_once_with(False)


def test_set_adc_range_writes_the_chip_immediately():
    driver = _ad5593r()

    driver.set_adc_range(1)

    driver._chip.set_adc_range_2x.assert_called_once_with(False)
    driver._chip.set_dac_range_2x.assert_not_called()


def test_set_adc_range_rejects_other_values():
    driver = _ad5593r()
    with pytest.raises(ValueError):
        driver.set_adc_range(3)


def test_set_vdd_rejects_other_values():
    driver = _ad5593r()
    with pytest.raises(ValueError):
        driver.set_vdd(12)


@pytest.mark.parametrize("adc_range, code, expected", [
    (2, 2048, 2.5),     # half scale at 2x is Vref
    (2, 4095, 4.9988),
    (1, 2048, 1.25),    # half scale at 1x is Vref / 2
    (1, 4095, 2.4994),
])
def test_adc_code_to_voltage_includes_the_range(adc_range, code, expected):
    """The ad5593r package's get_vref() does not include the 2x gain, so
    the driver must. Before testomatic-io#9 this returned half the real
    voltage at 2x."""
    driver = _ad5593r(adc_range=adc_range)

    assert driver.adc_code_to_voltage(code) == pytest.approx(expected, abs=1e-4)


def test_read_voltage_converts_with_the_range():
    driver = _ad5593r(adc_range=2)
    driver._chip.analog_read.return_value = 2048

    assert driver.read_voltage(3) == pytest.approx(2.5)


@pytest.mark.parametrize("adc_range, vdd, expected", [
    (2, 3.3, 3.135),    # VDD limits: 3.3V less 5%
    (2, 5.0, 4.75),     # VDD limits: 5V less 5%, below 2 x Vref
    (1, 3.3, 2.5),      # range limits
    (1, 5.0, 2.5),      # range limits
])
def test_adc_full_scale_is_the_lower_of_range_and_vdd(adc_range, vdd, expected):
    driver = _ad5593r(adc_range=adc_range, vdd=vdd)

    assert driver.get_adc_full_scale() == pytest.approx(expected)


@pytest.mark.parametrize("adc_range, vdd, code, expected", [
    # 2x at 3.3V: full scale 3.135V = code 2568.2
    (2, 3.3, 2568, False),
    (2, 3.3, 2569, True),
    (2, 3.3, 2703, True),   # capped at a nominal 3.3V VDD
    (2, 3.3, 4095, True),
    # 2x at 5V: full scale 4.75V = code 3891.2
    (2, 5.0, 3891, False),
    (2, 5.0, 3892, True),
    # 1x: the range sets the full scale, and the top code is just below it
    (1, 3.3, 4094, False),
    (1, 3.3, 4095, True),
    (1, 5.0, 4095, True),
])
def test_is_over_range(adc_range, vdd, code, expected):
    driver = _ad5593r(adc_range=adc_range, vdd=vdd)

    assert driver.is_over_range(code) is expected


def test_input_output_pin_modes_do_not_touch_range_bits():
    driver = AD5593RDriver(i2c_adapter=None)

    driver.pin_mode(3, INPUT)
    driver.pin_mode(3, OUTPUT)

    driver._chip.set_adc_range_2x.assert_not_called()
    driver._chip.set_dac_range_2x.assert_not_called()


def test_invalid_pin_mode_raises():
    driver = AD5593RDriver(i2c_adapter=None)
    with pytest.raises(ValueError):
        driver.pin_mode(3, "not-a-mode")


def test_identify_driver_matches_mcp23008_address():
    driver_cls, address = identify_driver(i2c_adapter=None, addresses=[MCP23008_ADDRESS])
    assert driver_cls is MCP23008Driver
    assert address == MCP23008_ADDRESS


def test_identify_driver_distinguishes_ad5593r_and_mcp23008():
    """Each address must resolve to its own driver, not cross-match --
    0x10 is AD5593R-only, 0x20 is MCP23008-only -- regardless of which
    order the scanned addresses are checked in."""
    driver_cls, address = identify_driver(
        i2c_adapter=None, addresses=[MCP23008_ADDRESS, AD5593R_ADDRESS]
    )
    assert driver_cls is MCP23008Driver
    assert address == MCP23008_ADDRESS

    driver_cls, address = identify_driver(
        i2c_adapter=None, addresses=[AD5593R_ADDRESS, MCP23008_ADDRESS]
    )
    assert driver_cls is AD5593RDriver
    assert address == AD5593R_ADDRESS


def test_mcp23008_digital_write_read_round_trip():
    driver = MCP23008Driver(i2c_adapter=None)

    driver.digital_write(2, 1)

    driver._chip.pin_mode.assert_called_with(2, "OUTPUT")
    driver._chip.digital_write.assert_called_once_with(2, 1)

    driver._chip.digital_read.return_value = 1
    assert driver.digital_read(2) == 1
    driver._chip.pin_mode.assert_called_with(2, "INPUT")


def test_mcp23008_toggle_flips_current_value():
    driver = MCP23008Driver(i2c_adapter=None)
    driver._chip.digital_read.return_value = 0

    driver.toggle(4)

    driver._chip.digital_write.assert_called_once_with(4, 1)


def test_mcp23008_pin_mode_adc_raises_not_implemented():
    driver = MCP23008Driver(i2c_adapter=None)
    with pytest.raises(NotImplementedError):
        driver.pin_mode(3, ADC)


def test_mcp23008_pin_mode_dac_raises_not_implemented():
    driver = MCP23008Driver(i2c_adapter=None)
    with pytest.raises(NotImplementedError):
        driver.pin_mode(3, DAC)


def test_mcp23008_analog_operations_fail_gracefully():
    """Not overridden by MCP23008Driver, so these fall through to
    ExpanderDriver's base implementation -- issue #8's "fail gracefully"
    requirement for a digital-only chip."""
    driver = MCP23008Driver(i2c_adapter=None)
    with pytest.raises(NotImplementedError):
        driver.analog_read(3)
    with pytest.raises(NotImplementedError):
        driver.analog_write(3, 100)
    with pytest.raises(NotImplementedError):
        driver.read_voltage(3)
    with pytest.raises(NotImplementedError):
        driver.set_vref(True)
    with pytest.raises(NotImplementedError):
        driver.get_dac_range()
    with pytest.raises(NotImplementedError):
        driver.set_adc_range(2)
    with pytest.raises(NotImplementedError):
        driver.get_adc_full_scale()
    with pytest.raises(NotImplementedError):
        driver.is_over_range(100)
    with pytest.raises(NotImplementedError):
        driver.adc_code_to_voltage(100)
    with pytest.raises(NotImplementedError):
        driver.set_vdd(3.3)


def test_mcp23008_invalid_pin_mode_raises_value_error():
    driver = MCP23008Driver(i2c_adapter=None)
    with pytest.raises(ValueError):
        driver.pin_mode(3, "not-a-mode")


def test_mcp23008_reset_calls_through_to_chip():
    driver = MCP23008Driver(i2c_adapter=None)
    driver.reset()
    driver._chip.reset.assert_called_once()
