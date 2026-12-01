"""
Sensirion SFC5xxx (SFC5500-0.5slpm) driver wrapper, timed flow program runner, and worker QThread.

Uses the official ``sensirion-shdlc-sfc5xxx`` + ``sensirion-shdlc-driver`` packages over USB-SHDLC
serial ports. All hardware calls go through an injectable factory so tests can run against a fake
device without physical hardware.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import serial.tools.list_ports
from PyQt6.QtCore import QMutex, QMutexLocker, QThread, pyqtSignal

from sensirion_shdlc_driver import ShdlcConnection, ShdlcSerialPort
from sensirion_shdlc_driver.errors import ShdlcError
from sensirion_shdlc_sfc5xxx import (
    Sfc5xxxMediumUnit,
    Sfc5xxxScaling,
    Sfc5xxxShdlcDevice,
    Sfc5xxxUnit,
    Sfc5xxxUnitPrefix,
    Sfc5xxxUnitTimeBase,
    Sfc5xxxValveInputSource,
)

AUTO_PORT = "Auto"
DEFAULT_BAUDRATE = 115200
DEFAULT_SLAVE_ADDRESS = 0

# Target working unit: Standard Liter / Minute (slpm = 20°C, 1013 hPa)
SLPM_UNIT = Sfc5xxxMediumUnit(
    Sfc5xxxUnitPrefix.ONE,
    Sfc5xxxUnit.STANDARD_LITER,
    Sfc5xxxUnitTimeBase.MINUTE,
)

CONNECTING = "Connecting"
SEARCHING = "Searching"
CONNECTED = "Connected"
DISCONNECTED = "Disconnected"
ERROR_STATE = "Error"


def _looks_like_bluetooth(info) -> bool:
    text = " ".join(str(x or "") for x in (info.description, info.hwid, info.device)).upper()
    return "BLUETOOTH" in text or "BTHENUM" in text


@dataclass(frozen=True)
class ProgramStep:
    duration_min: float
    flow_slpm: float


class FlowProgramRunner:
    """Evaluates a timed list of (duration_min, flow_slpm) steps.

    Always returns 0.0 slpm and marks itself finished once all steps have elapsed.
    """

    def __init__(self, steps: Sequence[Dict]):
        self.steps: List[ProgramStep] = []
        for raw in steps or ():
            try:
                dur = float(raw.get("duration_min", 0.0))
                flow = max(0.0, float(raw.get("flow_slpm", 0.0)))
            except (TypeError, ValueError, AttributeError):
                continue
            if dur > 0.0:
                self.steps.append(ProgramStep(duration_min=dur, flow_slpm=flow))
        self.started_at: Optional[float] = None

    @property
    def total_seconds(self) -> float:
        return sum(s.duration_min * 60.0 for s in self.steps)

    def start(self, now: Optional[float] = None):
        self.started_at = time.monotonic() if now is None else float(now)

    def stop(self):
        self.started_at = None

    @property
    def is_running(self) -> bool:
        return self.started_at is not None and bool(self.steps)

    def evaluate(self, now: Optional[float] = None) -> Tuple[bool, float, str]:
        """Return (still_running, target_flow_slpm, human_status)."""
        if self.started_at is None or not self.steps:
            return False, 0.0, "Idle"
        t = time.monotonic() if now is None else float(now)
        elapsed = max(0.0, t - self.started_at)
        cursor = 0.0
        total = len(self.steps)
        for idx, step in enumerate(self.steps, start=1):
            dur_s = step.duration_min * 60.0
            if elapsed < cursor + dur_s:
                rem = max(0.0, cursor + dur_s - elapsed)
                mins, secs = divmod(int(rem + 0.999), 60)
                return True, step.flow_slpm, f"Step {idx}/{total} ({mins:02d}:{secs:02d} left)"
            cursor += dur_s
        # Completed all steps -> always zero at the end
        self.started_at = None
        return False, 0.0, "Finished (0 slpm)"


def default_shdlc_factory(port: str, baudrate: int, slave_address: int = DEFAULT_SLAVE_ADDRESS):
    """Open an SFC5xxx SHDLC device on ``port``. Returns (port_obj, connection, device)."""
    shdlc_port = ShdlcSerialPort(port=port, baudrate=baudrate, additional_response_time=0.1)
    connection = ShdlcConnection(shdlc_port)
    device = Sfc5xxxShdlcDevice(connection, slave_address=slave_address)
    return shdlc_port, connection, device


def read_device_calibrations(device) -> List[Dict]:
    """Enumerate valid gas calibrations stored in the connected SFC5500."""
    calibrations: List[Dict] = []
    try:
        count = int(device.get_number_of_calibrations())
    except Exception:
        return calibrations
    for idx in range(count):
        try:
            if not device.get_calibration_validity(idx):
                continue
            gas = str(device.get_calibration_gas_description(idx)).strip()
            fullscale = float(device.get_calibration_fullscale(idx))
            unit = str(device.get_calibration_gas_unit(idx))
            calibrations.append({
                "index": idx,
                "gas": gas or f"Cal {idx}",
                "fullscale": fullscale,
                "unit": unit,
            })
        except Exception:
            continue
    return calibrations


def _safe_close_port(shdlc_port):
    if shdlc_port is None:
        return
    try:
        shdlc_port.close()
    except Exception:
        pass


def _safe_zero_and_close(device, shdlc_port):
    """Best-effort safety shutdown: set setpoint to 0 and close the valve before closing."""
    if device is not None:
        try:
            device.set_setpoint(0.0, Sfc5xxxScaling.USER_DEFINED)
        except Exception:
            try:
                device.set_setpoint(0.0, Sfc5xxxScaling.NORMALIZED)
            except Exception:
                pass
        try:
            device.set_valve_input_source(Sfc5xxxValveInputSource.FORCE_CLOSED)
        except Exception:
            pass
    _safe_close_port(shdlc_port)


class MfcThread(QThread):
    """Background worker managing one Sensirion SFC5500 controller."""

    reading_received = pyqtSignal(dict)
    link_state_changed = pyqtSignal(str, str)     # (state, detail)
    device_info_received = pyqtSignal(dict)       # serial, product, calibrations, active_cal, fullscale_slpm, port, identity
    error_occurred = pyqtSignal(str)

    def __init__(
        self,
        mfc_id: int,
        port: str = AUTO_PORT,
        baudrate: int = DEFAULT_BAUDRATE,
        expected_serial: str = "",
        calibration_index: Optional[int] = None,
        identity: Optional[Dict] = None,
        exclude_ports: Optional[Callable[[], Iterable[str]]] = None,
        shdlc_factory: Callable = default_shdlc_factory,
        comports: Callable = serial.tools.list_ports.comports,
        poll_interval: float = 0.4,
        parent=None,
    ):
        super().__init__(parent)
        self.mfc_id = int(mfc_id)
        self.port = port or AUTO_PORT
        self.baudrate = int(baudrate)
        self.expected_serial = (expected_serial or "").strip()
        self.calibration_index = calibration_index
        self.identity = dict(identity) if identity else {}
        self._exclude_ports = exclude_ports or (lambda: ())
        self._shdlc_factory = shdlc_factory
        self._comports = comports
        self.poll_interval = max(0.15, float(poll_interval))

        self._mutex = QMutex()
        self._running = False
        self._flow_running = False
        self._target_setpoint_slpm = 0.0
        self._requested_cal_index: Optional[int] = None
        self._refresh_cal_requested = False
        self._last_state = (None, None)
        self._active_port_obj = None
        self._active_device = None
        self._valve_closed = False

    # ------------------------------------------------------------------ thread-safe controls
    def set_flow_command(self, running: bool, setpoint_slpm: float):
        with QMutexLocker(self._mutex):
            self._flow_running = bool(running)
            self._target_setpoint_slpm = max(0.0, float(setpoint_slpm))

    def request_calibration(self, index: int):
        with QMutexLocker(self._mutex):
            self._requested_cal_index = int(index)

    def request_refresh_calibrations(self):
        with QMutexLocker(self._mutex):
            self._refresh_cal_requested = True

    def force_zero_and_close(self):
        """Immediately zero flow and close serial port (used on stop/exit/crash)."""
        with QMutexLocker(self._mutex):
            self._flow_running = False
            self._target_setpoint_slpm = 0.0
        port_obj, self._active_port_obj = self._active_port_obj, None
        dev, self._active_device = self._active_device, None
        _safe_zero_and_close(dev, port_obj)

    def stop(self):
        self._running = False
        with QMutexLocker(self._mutex):
            self._flow_running = False
            self._target_setpoint_slpm = 0.0
        self.wait(4000)
        self.force_zero_and_close()

    # ------------------------------------------------------------------ helpers
    def _emit_state(self, state: str, detail: str = ""):
        if (state, detail) != self._last_state:
            self._last_state = (state, detail)
            self.link_state_changed.emit(state, detail)

    def _sleep(self, seconds: float):
        end = time.monotonic() + seconds
        while self._running and time.monotonic() < end:
            time.sleep(0.05)

    def _list_ports(self) -> List:
        try:
            return list(self._comports())
        except Exception as exc:
            self.error_occurred.emit(f"MFC{self.mfc_id} port scan failed: {exc}")
            return []

    def _candidates(self) -> List:
        excluded = set(self._exclude_ports())
        ports = [
            p for p in self._list_ports()
            if p.device not in excluded and not _looks_like_bluetooth(p)
        ]
        ident = self.identity

        def rank(p):
            if ident.get("usb_serial") and p.serial_number == ident["usb_serial"]:
                return 0
            if ident.get("port") == p.device:
                return 1
            if ident.get("vid") is not None and (p.vid, p.pid) == (ident.get("vid"), ident.get("pid")):
                return 2
            return 3

        return sorted(ports, key=lambda p: (rank(p), p.device))

    @staticmethod
    def _is_access_denied(exc: BaseException) -> bool:
        if isinstance(exc, PermissionError):
            return True
        text = str(exc).lower()
        return "access is denied" in text or "permissionerror" in text or "busy" in text

    def _probe_port(self, device_name: str):
        """Try opening ``device_name`` and querying its SFC5xxx serial number.
        Returns (port_obj, conn, device, serial_str, denied_flag)."""
        for attempt in range(2):
            port_obj = None
            try:
                port_obj, conn, dev = self._shdlc_factory(device_name, self.baudrate, DEFAULT_SLAVE_ADDRESS)
                sn = str(dev.get_serial_number()).strip()
                return port_obj, conn, dev, sn, False
            except (ShdlcError, OSError, ValueError, Exception) as exc:
                _safe_close_port(port_obj)
                denied = self._is_access_denied(exc)
                if denied and attempt == 0 and self._running:
                    self._sleep(0.35)
                    continue
                return None, None, None, "", denied
        return None, None, None, "", False

    def _connect(self):
        manual = self.port != AUTO_PORT
        if manual:
            known = {p.device for p in self._list_ports()}
            if self.port not in known:
                self._emit_state(DISCONNECTED, f"{self.port} not present")
                return None
            self._emit_state(CONNECTING, f"opening {self.port}")
            port_obj, conn, dev, sn, denied = self._probe_port(self.port)
            if dev is None:
                msg = (
                    f"{self.port} in use / access denied"
                    if denied
                    else f"no SFC5500 response on {self.port} @ {self.baudrate}"
                )
                self._emit_state(DISCONNECTED, msg)
                return None
            if self.expected_serial and sn != self.expected_serial:
                _safe_close_port(port_obj)
                self._emit_state(
                    ERROR_STATE,
                    f"{self.port} has SN {sn} (expected {self.expected_serial})",
                )
                return None
            return port_obj, conn, dev, self.port, sn

        self._emit_state(SEARCHING, "searching for SFC5500")
        busy_ports = []
        for info in self._candidates():
            if not self._running:
                break
            self._emit_state(SEARCHING, f"checking {info.device}")
            port_obj, conn, dev, sn, denied = self._probe_port(info.device)
            if dev is None:
                if denied:
                    busy_ports.append(info.device)
                continue
            if self.expected_serial and sn != self.expected_serial:
                _safe_close_port(port_obj)
                continue
            return port_obj, conn, dev, info.device, sn

        if busy_ports:
            self._emit_state(
                DISCONNECTED,
                f"{', '.join(busy_ports)} in use / access denied",
            )
        elif self.expected_serial:
            self._emit_state(
                DISCONNECTED,
                f"SFC5500 SN {self.expected_serial} not found",
            )
        else:
            self._emit_state(DISCONNECTED, "SFC5500 not found")
        return None

    def _configure_device(self, dev, port_name: str, serial_str: str) -> Tuple[float, str, List[Dict]]:
        """Configure safety & slpm units on connect and read calibrations."""
        # Safety: do not resume previous setpoint automatically on power-up
        try:
            dev.set_setpoint_persist(False)
        except Exception:
            pass

        # Force 0 setpoint on connect before switching valve source
        try:
            dev.set_setpoint(0.0, Sfc5xxxScaling.NORMALIZED)
        except Exception:
            pass
        try:
            dev.set_valve_input_source(Sfc5xxxValveInputSource.FORCE_CLOSED)
            self._valve_closed = True
        except Exception:
            self._valve_closed = False

        calibrations = read_device_calibrations(dev)

        if self.calibration_index is not None:
            valid_indices = {c["index"] for c in calibrations}
            if not valid_indices or self.calibration_index in valid_indices:
                try:
                    dev.activate_calibration(int(self.calibration_index))
                except Exception as exc:
                    self.error_occurred.emit(f"MFC{self.mfc_id} calibration select failed: {exc}")

        # Ensure USER_DEFINED medium unit is slpm (Standard Liter / min) without redundant flash writes
        try:
            current_unit = dev.get_user_defined_medium_unit()
            if not isinstance(current_unit, Sfc5xxxMediumUnit) or current_unit != SLPM_UNIT:
                dev.set_user_defined_medium_unit(SLPM_UNIT)
        except Exception as exc:
            self.error_occurred.emit(f"MFC{self.mfc_id} unit config warning: {exc}")

        try:
            fullscale = float(dev.get_user_defined_fullscale())
        except Exception:
            try:
                fullscale = float(dev.get_current_fullscale())
            except Exception:
                fullscale = 0.5

        try:
            gas = str(dev.get_current_gas_description()).strip() or "Gas"
        except Exception:
            gas = "Gas"

        try:
            product = str(dev.get_product_name()).strip()
        except Exception:
            product = "SFC5500"

        ident = dict(self.identity)
        for info in self._list_ports():
            if info.device == port_name:
                ident = {
                    "port": port_name,
                    "vid": info.vid,
                    "pid": info.pid,
                    "usb_serial": info.serial_number,
                }
                break
        self.identity = ident

        self.device_info_received.emit({
            "serial_number": serial_str,
            "product": product,
            "port": port_name,
            "gas": gas,
            "fullscale_slpm": fullscale,
            "calibrations": calibrations,
            "calibration_index": self.calibration_index,
            "identity": ident,
        })
        return fullscale, gas, calibrations

    # ------------------------------------------------------------------ main loop
    def run(self):
        self._running = True
        delay = 1.0
        while self._running:
            conn_bundle = None
            try:
                conn_bundle = self._connect()
            except Exception as exc:
                self.error_occurred.emit(f"MFC{self.mfc_id} connect error: {exc}")

            if conn_bundle is None:
                self._sleep(delay)
                delay = min(delay * 1.5, 4.0)
                continue

            port_obj, _conn, dev, port_name, serial_str = conn_bundle
            self._active_port_obj = port_obj
            self._active_device = dev
            delay = 1.0

            try:
                fullscale, gas, calibrations = self._configure_device(dev, port_name, serial_str)
                self._emit_state(CONNECTED, f"{port_name} (SN {serial_str})")

                while self._running:
                    # Check pending calibration switch or refresh
                    with QMutexLocker(self._mutex):
                        req_cal = self._requested_cal_index
                        self._requested_cal_index = None
                        req_refresh = self._refresh_cal_requested
                        self._refresh_cal_requested = False
                        flow_running = self._flow_running
                        target_sp = self._target_setpoint_slpm

                    if req_cal is not None and req_cal != self.calibration_index:
                        dev.activate_calibration(req_cal)
                        self.calibration_index = req_cal
                        fullscale = float(dev.get_user_defined_fullscale())
                        gas = str(dev.get_current_gas_description()).strip() or "Gas"
                        self.device_info_received.emit({
                            "serial_number": serial_str,
                            "port": port_name,
                            "gas": gas,
                            "fullscale_slpm": fullscale,
                            "calibrations": calibrations,
                            "calibration_index": req_cal,
                            "identity": self.identity,
                        })
                    elif req_refresh:
                        calibrations = read_device_calibrations(dev)
                        self.device_info_received.emit({
                            "serial_number": serial_str,
                            "port": port_name,
                            "gas": gas,
                            "fullscale_slpm": fullscale,
                            "calibrations": calibrations,
                            "calibration_index": self.calibration_index,
                            "identity": self.identity,
                        })

                    # Apply valve mode & setpoint safely
                    if flow_running:
                        applied_sp = min(max(0.0, target_sp), fullscale) if fullscale > 0 else max(0.0, target_sp)
                        if self._valve_closed:
                            dev.set_valve_input_source(Sfc5xxxValveInputSource.CONTROLLER)
                            self._valve_closed = False
                        measured = float(
                            dev.set_setpoint_and_read_measured_value(applied_sp, Sfc5xxxScaling.USER_DEFINED)
                        )
                    else:
                        applied_sp = 0.0
                        if not self._valve_closed:
                            dev.set_setpoint(0.0, Sfc5xxxScaling.USER_DEFINED)
                            try:
                                dev.set_valve_input_source(Sfc5xxxValveInputSource.FORCE_CLOSED)
                                self._valve_closed = True
                            except Exception:
                                pass
                        measured = float(dev.read_measured_value(Sfc5xxxScaling.USER_DEFINED))

                    self.reading_received.emit({
                        "flow_slpm": measured,
                        "setpoint_slpm": applied_sp,
                        "running": flow_running,
                        "gas": gas,
                        "fullscale_slpm": fullscale,
                        "serial_number": serial_str,
                        "port": port_name,
                    })
                    self._sleep(self.poll_interval)

            except Exception as exc:
                if self._running:
                    self.error_occurred.emit(f"MFC{self.mfc_id} on {port_name}: {exc}")
                    self._emit_state(DISCONNECTED, f"{port_name} lost - reconnecting")
            finally:
                self._active_port_obj = None
                self._active_device = None
                _safe_zero_and_close(dev, port_obj)
                self._valve_closed = False

            if self._running:
                self._sleep(1.0)

        self._emit_state(DISCONNECTED, "stopped")
