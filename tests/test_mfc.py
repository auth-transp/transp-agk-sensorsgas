"""Unit tests for Sensirion SFC5500 driver wrapper, timed flow program runner, and MfcThread."""
import time
from types import SimpleNamespace

import pytest
from sensirion_shdlc_sfc5xxx import (
    Sfc5xxxMediumUnit,
    Sfc5xxxScaling,
    Sfc5xxxUnit,
    Sfc5xxxUnitPrefix,
    Sfc5xxxUnitTimeBase,
    Sfc5xxxValveInputSource,
)

from mfc_driver import (
    CONNECTED,
    DISCONNECTED,
    SLPM_UNIT,
    FlowProgramRunner,
    MfcThread,
)


# ---------------------------------------------------------------- FlowProgramRunner
def test_flow_program_steps_and_always_zero_at_end():
    runner = FlowProgramRunner([
        {"duration_min": 5.0, "flow_slpm": 0.2},
        {"duration_min": 10.0, "flow_slpm": 0.0},
        {"duration_min": 5.0, "flow_slpm": 0.2},
    ])
    t0 = 1000.0
    runner.start(now=t0)

    still, flow, txt = runner.evaluate(now=t0 + 60.0)
    assert still and flow == pytest.approx(0.2) and "Step 1/3" in txt

    still, flow, txt = runner.evaluate(now=t0 + 5 * 60.0 + 10.0)
    assert still and flow == pytest.approx(0.0) and "Step 2/3" in txt

    still, flow, txt = runner.evaluate(now=t0 + 15 * 60.0 + 1.0)
    assert still and flow == pytest.approx(0.2) and "Step 3/3" in txt

    # After 20 min total: stops and returns 0.0 slpm
    still, flow, txt = runner.evaluate(now=t0 + 20 * 60.0)
    assert not still and flow == 0.0 and "0 slpm" in txt
    assert not runner.is_running


# ---------------------------------------------------------------- MfcThread with FakeSfcDevice
class FakePort:
    def __init__(self, device):
        self.device = device
        self.closed = False

    def close(self):
        self.closed = True


class FakeSfcDevice:
    def __init__(self, serial_number, calibrations=None, unit=None):
        self.serial_number = serial_number
        self.calibrations = calibrations or [
            {"index": 0, "gas": "N2", "fullscale": 0.5, "unit": "slm"},
            {"index": 1, "gas": "Air", "fullscale": 0.5, "unit": "slm"},
        ]
        self.active_cal = 0
        self.user_unit = unit or Sfc5xxxMediumUnit(
            Sfc5xxxUnitPrefix.MILLI, Sfc5xxxUnit.STANDARD_LITER, Sfc5xxxUnitTimeBase.MINUTE
        )
        self.persist = True
        self.valve = Sfc5xxxValveInputSource.CONTROLLER
        self.setpoint = 0.0
        self.measured_override = None
        self.disconnected = False

    def get_serial_number(self):
        if self.disconnected:
            raise OSError("device disconnected")
        return self.serial_number

    def get_product_name(self):
        return "SFC5500-0.5slpm"

    def set_setpoint_persist(self, persist):
        self.persist = persist

    def get_number_of_calibrations(self):
        return len(self.calibrations)

    def get_calibration_validity(self, index):
        return 0 <= index < len(self.calibrations)

    def get_calibration_gas_description(self, index):
        return self.calibrations[index]["gas"]

    def get_calibration_fullscale(self, index):
        return self.calibrations[index]["fullscale"]

    def get_calibration_gas_unit(self, index):
        return self.calibrations[index]["unit"]

    def activate_calibration(self, index):
        self.active_cal = index

    def get_user_defined_medium_unit(self):
        return self.user_unit

    def set_user_defined_medium_unit(self, unit):
        self.user_unit = unit

    def get_user_defined_fullscale(self):
        return self.calibrations[self.active_cal]["fullscale"]

    def get_current_gas_description(self):
        return self.calibrations[self.active_cal]["gas"]

    def set_valve_input_source(self, source):
        if self.disconnected:
            raise OSError("device disconnected")
        self.valve = source

    def set_setpoint(self, value, scaling):
        self.setpoint = float(value)

    def read_measured_value(self, scaling):
        if self.disconnected:
            raise OSError("device disconnected")
        if self.measured_override is not None:
            return self.measured_override
        return self.setpoint if self.valve == Sfc5xxxValveInputSource.CONTROLLER else 0.0

    def set_setpoint_and_read_measured_value(self, value, scaling):
        self.setpoint = float(value)
        return self.read_measured_value(scaling)


@pytest.fixture
def qapp():
    from PyQt6.QtCore import QCoreApplication
    return QCoreApplication.instance() or QCoreApplication([])


def wait_for(predicate, timeout=6.0):
    from PyQt6.QtCore import QCoreApplication
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_mfc_serial_binding_safety_and_zero_on_stop(qapp):
    dev1 = FakeSfcDevice("SFC-111")
    dev2 = FakeSfcDevice("SFC-222")
    ports = {
        "COM10": (SimpleNamespace(device="COM10", description="USB Serial", hwid="USB VID:PID=0403:6001",
                                  vid=0x0403, pid=0x6001, serial_number="USB1"), dev1),
        "COM11": (SimpleNamespace(device="COM11", description="USB Serial", hwid="USB VID:PID=0403:6001",
                                  vid=0x0403, pid=0x6001, serial_number="USB2"), dev2),
    }

    def factory(port_name, baud, addr):
        return FakePort(port_name), object(), ports[port_name][1]

    th = MfcThread(
        mfc_id=2,
        port="Auto",
        expected_serial="SFC-222",
        calibration_index=1,
        shdlc_factory=factory,
        comports=lambda: [p[0] for p in ports.values()],
        poll_interval=0.15,
    )
    readings, infos, states = [], [], []
    th.reading_received.connect(readings.append)
    th.device_info_received.connect(infos.append)
    th.link_state_changed.connect(lambda s, d: states.append((s, d)))

    th.start()
    try:
        assert wait_for(lambda: len(readings) >= 2 and len(infos) >= 1)
        assert infos[0]["serial_number"] == "SFC-222"
        assert infos[0]["port"] == "COM11"
        assert dev2.persist is False
        assert isinstance(dev2.user_unit, Sfc5xxxMediumUnit) and dev2.user_unit == SLPM_UNIT
        assert dev2.active_cal == 1
        assert dev2.valve == Sfc5xxxValveInputSource.FORCE_CLOSED
        assert readings[-1]["flow_slpm"] == 0.0 and not readings[-1]["running"]

        # Start flowing 0.25 slpm (clamped to fullscale 0.5)
        th.set_flow_command(True, 0.25)
        assert wait_for(lambda: readings[-1]["running"] and readings[-1]["flow_slpm"] == pytest.approx(0.25))
        assert dev2.valve == Sfc5xxxValveInputSource.CONTROLLER
    finally:
        th.stop()

    # Safety: stop forces 0 setpoint and closes valve
    assert dev2.setpoint == 0.0
    assert dev2.valve == Sfc5xxxValveInputSource.FORCE_CLOSED
    assert wait_for(lambda: states[-1][0] == DISCONNECTED)


def test_mfc_access_denied_recovers(qapp):
    dev = FakeSfcDevice("SFC-111")
    info = SimpleNamespace(device="COM10", description="USB Serial", hwid="USB", vid=0x0403, pid=0x6001, serial_number="U1")
    locked = {"flag": True}

    def factory(port_name, baud, addr):
        if locked["flag"]:
            raise PermissionError(13, "Access is denied")
        return FakePort(port_name), object(), dev

    th = MfcThread(mfc_id=1, port="Auto", shdlc_factory=factory, comports=lambda: [info], poll_interval=0.15)
    states, readings = [], []
    th.link_state_changed.connect(lambda s, d: states.append((s, d)))
    th.reading_received.connect(readings.append)
    th.start()
    try:
        assert wait_for(lambda: any("access denied" in d.lower() for _, d in states))
        locked["flag"] = False
        assert wait_for(lambda: any(s == CONNECTED for s, _ in states) and len(readings) >= 1)
    finally:
        th.stop()
