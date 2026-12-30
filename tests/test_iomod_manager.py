"""
BlinkaI2CAdapter and IOModManager/tca9548a integration.

IOModManager.scan_modules()/_get_module() previously had no test coverage
at all -- only the individual drivers were tested directly. That gap is
exactly the shape of a real bug hit on real hardware (a stale, non-editable
testomatic-io install silently missing the newly-added MCP23008 driver);
the bug itself wasn't in this glue code, but nothing here would have
caught a *real* wiring mistake either, e.g. passing the wrong object to a
driver constructor or scanning the wrong channel. These tests cover that
level directly.
"""

import pytest

import testomatic_io.iomod.manager as manager_module
from testomatic_io.iomod import IOModManager
from testomatic_io.iomod.drivers.ad5593r import AD5593RDriver
from testomatic_io.iomod.drivers.mcp23008 import MCP23008Driver


class FakeBlinkaBus:
    """
    Simulates a shared upstream Blinka I2C bus with the TCA9548A mux's
    control register at 0x70, an AD5593R behind channel 0, and an MCP23008
    behind channel 3 -- mirroring real IOMOD wiring (see issue with tester4,
    which had AD5593R on channels 0/2 and MCP23008 on channels 1/3).
    """

    def __init__(self):
        self.control = 0x00

    def writeto(self, address, buffer, **kwargs):
        if address == 0x70:
            self.control = buffer[0]

    def readfrom_into(self, address, buffer, **kwargs):
        if address == 0x70:
            buffer[0] = self.control

    def scan(self):
        found = [0x70]
        if self.control & (1 << 0):
            found.append(0x10)  # AD5593R on channel 0
        if self.control & (1 << 3):
            found.append(0x20)  # MCP23008 on channel 3
        return found


def test_blinka_i2c_adapter_writeto_and_readfrom_round_trip():
    bus = FakeBlinkaBus()
    adapter = manager_module.BlinkaI2CAdapter(bus)

    adapter.writeto(0x70, bytes([0x05]))

    assert bus.control == 0x05
    assert adapter.readfrom(0x70, 1) == bytes([0x05])


def test_blinka_i2c_adapter_scan_delegates_to_bus():
    bus = FakeBlinkaBus()
    bus.control = 1 << 0
    adapter = manager_module.BlinkaI2CAdapter(bus)

    assert adapter.scan() == [0x70, 0x10]


def test_scan_modules_finds_ad5593r_and_mcp23008_on_different_channels():
    iomod = IOModManager()
    iomod.init(i2c_bus=FakeBlinkaBus())

    assert iomod.scan_modules() == ["A", "D"]


def test_get_module_selects_correct_driver_per_channel():
    iomod = IOModManager()
    iomod.init(i2c_bus=FakeBlinkaBus())

    assert isinstance(iomod._get_module(0), AD5593RDriver)
    assert isinstance(iomod._get_module(3), MCP23008Driver)


def test_get_module_caches_driver_instance():
    iomod = IOModManager()
    iomod.init(i2c_bus=FakeBlinkaBus())

    first = iomod._get_module(0)
    second = iomod._get_module(0)

    assert first is second


def test_get_module_raises_for_empty_channel():
    iomod = IOModManager()
    iomod.init(i2c_bus=FakeBlinkaBus())

    try:
        iomod._get_module(5)
        raise AssertionError("expected RuntimeError for a channel with no expander")
    except RuntimeError:
        pass


def test_set_vdd_and_adc_range_reach_the_cached_driver():
    """The settings are kept on the driver instance, which the manager
    caches, so they stay set for every later call on that module."""
    iomod = IOModManager()
    iomod.init(i2c_bus=FakeBlinkaBus())
    driver = iomod._get_module(0)
    driver._chip.get_vref.return_value = 2.5

    iomod.set_vdd("A", 5.0)
    iomod.set_adc_range("A", 2)

    assert iomod.get_vdd("A") == 5.0
    assert iomod.get_adc_range("A") == 2
    assert iomod.get_adc_full_scale("A") == 4.75
    assert iomod.adc_code_to_voltage("A", 2048) == 2.5
    assert iomod.is_over_range("A", 4095) is True


def test_adc_buffer_setting_reaches_the_cached_driver():
    iomod = IOModManager()
    iomod.init(i2c_bus=FakeBlinkaBus())

    assert iomod.get_adc_buffer("A") is True
    iomod.set_adc_buffer("A", False)

    assert iomod.get_adc_buffer("A") is False
    iomod._get_module(0)._chip.enable_adc_buffer.assert_called_with(False)


def test_set_vdd_on_a_digital_only_module_raises_not_implemented():
    iomod = IOModManager()
    iomod.init(i2c_bus=FakeBlinkaBus())

    try:
        iomod.set_vdd("D", 3.3)
        raise AssertionError("expected NotImplementedError for an MCP23008 module")
    except NotImplementedError:
        pass


def test_detect_type_gives_the_chip_name_or_none():
    iomod = IOModManager()
    iomod.init(i2c_bus=FakeBlinkaBus())

    assert iomod.detect_type("A") == "AD5593R"
    assert iomod.detect_type("d") == "MCP23008"
    assert iomod.detect_type("B") is None
    assert iomod.modules == {}  # no driver was initialized


def test_detect_type_scans_again_and_ignores_the_cached_driver():
    class EmptyBus(FakeBlinkaBus):
        def scan(self):
            return [0x70]

    iomod = IOModManager()
    iomod.init(i2c_bus=FakeBlinkaBus())
    cached = iomod._get_module(0)
    iomod.tca = manager_module.tca9548a.TCA9548A(
        0x70, i2c_bus=manager_module.BlinkaI2CAdapter(EmptyBus()))

    assert iomod.detect_type("A") is None
    assert iomod.modules[0] is cached


def test_detect_type_needs_init():
    with pytest.raises(RuntimeError):
        IOModManager().detect_type("A")
