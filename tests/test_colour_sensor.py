"""
ColourSensor (VEML3328SL) tests, against a fake smbus2-shaped bus that
models the two TCA9548A muxes and the sensor's registers. The bus-level
sequence these check is the one first verified by hand on Tester3.
"""

import pytest

import testomatic_io.colour_sensor as colour_module
from testomatic_io.colour_sensor import ColourReading, ColourSensor

IOMOD_MUX = 0x70
SENSOR_MUX = 0x71
SENSOR = 0x10


class FakeBus:
    """
    Bus 1 with the IOMOD mux at 0x70, a second mux at 0x71, and a
    VEML3328SL at 0x10 behind 0x71 channel `sensor_chan`. Records every
    write so tests can check the routing order.
    """

    def __init__(self, sensor_chan=0, device_id=0x28, registers=None):
        self.mux = {IOMOD_MUX: 0x01, SENSOR_MUX: 0x00}  # an IOMOD channel left selected
        self.sensor_chan = sensor_chan
        self.registers = {0x00: 0x8001, 0x0C: 0x0100 | device_id,
                          0x04: 5000, 0x05: 1200, 0x06: 3000, 0x07: 800, 0x08: 150}
        self.registers.update(registers or {})
        self.log = []

    def _sensor_connected(self):
        return bool(self.mux[SENSOR_MUX] & (1 << self.sensor_chan))

    def write_byte(self, address, value):
        if address not in self.mux:
            raise OSError(121, "Remote I/O error")
        self.mux[address] = value
        self.log.append(("mux", address, value))

    def read_word_data(self, address, register):
        if address != SENSOR or not self._sensor_connected():
            raise OSError(121, "Remote I/O error")
        # The read must happen with no IOMOD AD5593R (also 0x10) on the bus.
        assert self.mux[IOMOD_MUX] == 0x00, "IOMOD mux still had a channel selected"
        return self.registers[register]

    def write_word_data(self, address, register, value):
        if address != SENSOR or not self._sensor_connected():
            raise OSError(121, "Remote I/O error")
        self.registers[register] = value
        self.log.append(("word", register, value))


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(colour_module.time, "sleep", sleeps.append)
    return sleeps


def make_sensor(bus):
    sensor = ColourSensor()
    sensor.init(bus=bus)
    return sensor


def test_read_returns_all_channels_and_lux():
    bus = FakeBus()
    reading = make_sensor(bus).read(SENSOR, mux_addr=SENSOR_MUX, mux_chan=0)

    assert reading == ColourReading(clear=5000, red=1200, green=3000, blue=800, ir=150,
                                    lux=pytest.approx(9.0))


def test_read_routes_powers_on_then_shuts_down_and_disconnects(no_sleep):
    bus = FakeBus()
    make_sensor(bus).read(SENSOR, mux_addr=SENSOR_MUX, mux_chan=0)

    assert bus.log == [
        ("mux", IOMOD_MUX, 0x00),       # IOMOD channels off first
        ("mux", SENSOR_MUX, 0x01),      # then the sensor's channel on
        ("word", 0x00, 0x0010),         # power on: 100 ms, gain x1
        ("word", 0x00, 0x8001),         # shutdown after reading
        ("mux", SENSOR_MUX, 0x00),      # sensor's channel off again
    ]
    assert no_sleep == [pytest.approx(0.25)]


def test_integration_time_sets_conf_bits_wait_and_lux_scale(no_sleep):
    bus = FakeBus()
    reading = make_sensor(bus).read(SENSOR, mux_addr=SENSOR_MUX, mux_chan=0, integration_ms=400)

    assert ("word", 0x00, 0x0030) in bus.log
    assert no_sleep == [pytest.approx(1.0)]
    assert reading.lux == pytest.approx(3000 * 0.003 / 4)


def test_selects_the_requested_mux_channel():
    bus = FakeBus(sensor_chan=5)
    make_sensor(bus).read(SENSOR, mux_addr=SENSOR_MUX, mux_chan=5)

    assert ("mux", SENSOR_MUX, 1 << 5) in bus.log


def test_wrong_device_id_raises_and_still_disconnects_mux():
    bus = FakeBus(device_id=0x55)

    with pytest.raises(RuntimeError, match="not a VEML3328SL"):
        make_sensor(bus).read(SENSOR, mux_addr=SENSOR_MUX, mux_chan=0)
    assert bus.mux[SENSOR_MUX] == 0x00


def test_absent_sensor_raises_runtime_error_naming_its_location():
    bus = FakeBus(sensor_chan=3)  # sensor is actually on channel 3

    with pytest.raises(RuntimeError, match=r"0x10 \(mux 0x71 channel 0\)"):
        make_sensor(bus).read(SENSOR, mux_addr=SENSOR_MUX, mux_chan=0)
    assert bus.mux[SENSOR_MUX] == 0x00


def test_sensor_behind_iomod_mux_selects_only_that_channel():
    bus = FakeBus()
    # Rewire: sensor on IOMOD mux channel 2 instead.
    bus._sensor_connected = lambda: bool(bus.mux[IOMOD_MUX] & (1 << 2))
    bus.read_word_data = lambda address, register: bus.registers[register]

    make_sensor(bus).read(SENSOR, mux_addr=IOMOD_MUX, mux_chan=2)

    assert bus.log[0] == ("mux", IOMOD_MUX, 1 << 2)
    assert bus.log[-1] == ("mux", IOMOD_MUX, 0x00)


@pytest.mark.parametrize("kwargs", [
    {"integration_ms": 75},
    {"mux_addr": SENSOR_MUX, "mux_chan": None},
    {"mux_addr": SENSOR_MUX, "mux_chan": 8},
])
def test_invalid_arguments_raise_value_error(kwargs):
    with pytest.raises(ValueError):
        make_sensor(FakeBus()).read(SENSOR, **kwargs)


def test_bus_is_not_opened_until_first_read(monkeypatch):
    opened = []
    monkeypatch.setattr(colour_module.smbus2, "SMBus", lambda n: opened.append(n) or FakeBus())

    sensor = ColourSensor()
    sensor.init()
    assert opened == []

    sensor.read(SENSOR, mux_addr=SENSOR_MUX, mux_chan=0)
    assert opened == [1]
