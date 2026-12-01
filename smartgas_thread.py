"""
Resilient serial reader for the smartGAS ANAREX analyzer (RS232 text telegrams).

Why the old script needed a USB re-plug + restart, and what is done about it here:

* Port opened once, any I/O error ended the program        -> reopen loop with back-off, forever.
* A USB-RS232 (CH340) adapter often has no serial number, so Windows can give it another COM
  number after a re-plug                                    -> "Auto" mode re-detects the analyzer
  by remembered USB VID:PID / serial number and by listening for a valid telegram.
* ``readline()`` blocked / mis-framed after noise or a stream joined mid-line
                                                            -> byte-level framing that resyncs on '['.
* Silent stall (cable, analyzer standby, text output switched off) looked like "still connected"
                                                            -> watchdog: NO_DATA after a timeout,
                                                               port is closed and re-opened later.
* Probing never writes to a port - it only listens - so other instruments are not disturbed.
"""
from __future__ import annotations

import time
from typing import Callable, Dict, Iterable, List, Optional, Set

import serial
import serial.tools.list_ports
from PyQt6.QtCore import QThread, pyqtSignal

from smartgas_protocol import (ChecksumGate, Telegram, TelegramError, TelegramExtractor,
                               parse_telegram)

AUTO_PORT = "Auto"

# Link states reported to the GUI
SEARCHING = "Searching"
CONNECTING = "Connecting"
CONNECTED = "Connected"
NO_DATA = "No data"
DISCONNECTED = "Disconnected"


def default_serial_factory(port: str, baudrate: int):
    return serial.Serial(port, baudrate, bytesize=8, parity="N", stopbits=1,
                         timeout=0.25, write_timeout=1.0)


def _looks_like_bluetooth(info) -> bool:
    text = " ".join(str(x or "") for x in (info.description, info.hwid, info.device)).upper()
    return "BLUETOOTH" in text or "BTHENUM" in text   # opening these can block for many seconds


class SmartGasThread(QThread):
    telegram_received = pyqtSignal(object)        # smartgas_protocol.Telegram
    link_state_changed = pyqtSignal(str, str)     # (state, human readable detail)
    port_identified = pyqtSignal(str, object)     # (port, {"vid","pid","serial","port"})
    event_logged = pyqtSignal(str)                # connection events for the log file / UI

    def __init__(self, port: str = AUTO_PORT, baudrate: int = 9600,
                 identity: Optional[Dict] = None,
                 exclude_ports: Optional[Callable[[], Iterable[str]]] = None,
                 no_data_timeout: float = 10.0,
                 probe_seconds: float = 3.0,
                 serial_factory: Callable = default_serial_factory,
                 comports: Callable = serial.tools.list_ports.comports,
                 parent=None):
        super().__init__(parent)
        self.port = port or AUTO_PORT
        self.baudrate = int(baudrate)
        self.identity = dict(identity) if identity else {}
        self._exclude_ports = exclude_ports or (lambda: ())
        self.no_data_timeout = max(2.0, float(no_data_timeout))
        self.probe_seconds = probe_seconds
        self._serial_factory = serial_factory
        self._comports = comports
        self._running = False
        self._last_state = (None, None)
        self._bytes_seen = 0
        self._bad_frames = 0
        self._active_ser = None
        self.reconnect_count = 0

    # ------------------------------------------------------------------ helpers
    def _emit_state(self, state: str, detail: str = ""):
        if (state, detail) != self._last_state:
            self._last_state = (state, detail)
            self.link_state_changed.emit(state, detail)

    def _event(self, text: str):
        print(f"[SmartGas] {text}")
        self.event_logged.emit(text)

    def _sleep(self, seconds: float):
        end = time.monotonic() + seconds
        while self._running and time.monotonic() < end:
            time.sleep(0.05)

    def _list_ports(self) -> List:
        try:
            return list(self._comports())
        except Exception as exc:                      # enumeration can fail transiently on Windows
            self._event(f"port enumeration failed: {exc}")
            return []

    def _candidates(self) -> List:
        """Ports worth probing, most likely first."""
        excluded = set(self._exclude_ports())
        ports = [p for p in self._list_ports()
                 if p.device not in excluded and not _looks_like_bluetooth(p)]
        ident = self.identity

        def rank(p):
            if ident.get("serial") and p.serial_number == ident["serial"]:
                return 0
            if ident.get("vid") is not None and (p.vid, p.pid) == (ident.get("vid"), ident.get("pid")):
                return 1
            if ident.get("port") == p.device:
                return 2
            return 3
        return sorted(ports, key=lambda p: (rank(p), p.device))

    def force_close_port(self):
        """Immediately close any open serial handle (safe to call on shutdown/crash)."""
        ser, self._active_ser = self._active_ser, None
        if ser is not None:
            self._safe_close(ser)

    def stop(self):
        self._running = False
        self.force_close_port()
        self.wait(5000)

    # ------------------------------------------------------------------ framing
    def _drain(self, ser, extractor: TelegramExtractor, gate: ChecksumGate) -> List[Telegram]:
        """Read whatever is available and return the valid telegrams contained in it."""
        waiting = ser.in_waiting
        data = ser.read(waiting if waiting > 0 else 1)
        out: List[Telegram] = []
        if not data:
            return out
        self._bytes_seen += len(data)
        for frame in extractor.feed(data):
            try:
                telegram = parse_telegram(frame)
            except TelegramError:
                self._bad_frames += 1
                continue
            if gate.accept(telegram):
                out.append(telegram)
            else:
                self._bad_frames += 1
        return out

    def _probe(self, ser, seconds: float):
        """Listen (never write) on an opened port; return (extractor, gate, telegrams)."""
        extractor, gate = TelegramExtractor(), ChecksumGate()
        end = time.monotonic() + seconds
        found: List[Telegram] = []
        while self._running and time.monotonic() < end and not found:
            found = self._drain(ser, extractor, gate)
        return extractor, gate, found

    # ------------------------------------------------------------------ connect
    @staticmethod
    def _is_access_denied(exc: BaseException) -> bool:
        if isinstance(exc, PermissionError):
            return True
        text = str(exc).lower()
        return "access is denied" in text or "permissionerror" in text or "busy" in text

    def _open(self, device: str):
        """Open ``device``. Returns (ser, denied_flag). Retries briefly once on transient
        Access Denied (e.g. Windows still releasing a CH340 handle right after a restart)."""
        for attempt in range(2):
            try:
                ser = self._serial_factory(device, self.baudrate)
                self._active_ser = ser
                return ser, False
            except (serial.SerialException, OSError, ValueError) as exc:
                denied = self._is_access_denied(exc)
                if denied and attempt == 0 and self._running:
                    self._sleep(0.4)
                    continue
                self._event(f"cannot open {device}: {exc}")
                return None, denied
        return None, False

    def _connect(self):
        """
        Return (ser, device, extractor, gate, first_telegrams) or None.
        A port that opens but is silent is still returned in Auto mode if it matches the remembered
        adapter, so the UI can say "no data - enable text output" instead of searching forever.
        """
        self._bytes_seen = 0
        self._bad_frames = 0
        manual = self.port != AUTO_PORT
        if manual:
            known = {p.device for p in self._list_ports()}
            if self.port not in known:
                self._emit_state(DISCONNECTED, f"{self.port} not present - plug in the adapter")
                return None
            self._emit_state(CONNECTING, f"opening {self.port}")
            ser, denied = self._open(self.port)
            if ser is None:
                detail = (f"{self.port} in use / access denied - close any other program using it "
                          f"or re-plug the USB adapter") if denied else (
                          f"{self.port} cannot be opened (in use by another program?)")
                self._emit_state(DISCONNECTED, detail)
                return None
            extractor, gate, found = self._probe(ser, self.probe_seconds)
            if not self._running:
                self._safe_close(ser)
                return None
            return ser, self.port, extractor, gate, found

        self._emit_state(SEARCHING, "looking for the ANAREX analyzer")
        silent_match = None
        busy_ports = []
        for info in self._candidates():
            if not self._running:
                break
            ser, denied = self._open(info.device)
            if ser is None:
                if denied:
                    busy_ports.append(info.device)
                continue
            self._emit_state(SEARCHING, f"listening on {info.device}")
            extractor, gate, found = self._probe(ser, self.probe_seconds)
            if not self._running:
                self._safe_close(ser)
                break
            if found:
                if silent_match:
                    self._safe_close(silent_match[0])
                self._active_ser = ser
                return ser, info.device, extractor, gate, found
            remembered = (self.identity.get("port") == info.device
                          or (self.identity.get("vid") is not None
                              and (info.vid, info.pid) == (self.identity.get("vid"), self.identity.get("pid"))))
            if remembered and silent_match is None:
                silent_match = (ser, info.device, extractor, gate, [])
            else:
                self._safe_close(ser)
        if silent_match and self._running:
            self._active_ser = silent_match[0]
            return silent_match
        if silent_match:
            self._safe_close(silent_match[0])
        if busy_ports:
            self._emit_state(
                DISCONNECTED,
                f"{', '.join(busy_ports)} in use / access denied - close other program or re-plug USB"
            )
        else:
            self._emit_state(DISCONNECTED, "analyzer not found - check USB/RS232 cable and COM set")
        return None

    def _safe_close(self, ser):
        if self._active_ser is ser:
            self._active_ser = None
        try:
            ser.close()
        except Exception:
            pass

    def _remember(self, device: str):
        for info in self._list_ports():
            if info.device == device:
                ident = {"vid": info.vid, "pid": info.pid, "serial": info.serial_number, "port": device}
                if ident != self.identity:
                    self.identity = ident
                    self.port_identified.emit(device, ident)
                return
        if self.identity.get("port") != device:
            self.identity = {**self.identity, "port": device}
            self.port_identified.emit(device, self.identity)

    # ------------------------------------------------------------------ main loop
    def run(self):
        self._running = True
        delay = 1.0
        ever_connected = False
        while self._running:
            link = None
            try:
                link = self._connect()
            except Exception as exc:                  # never let the thread die
                self._event(f"connect error: {type(exc).__name__}: {exc}")
            if link is None:
                self._sleep(delay)
                delay = min(delay * 1.5, 5.0)
                continue

            ser, device, extractor, gate, first = link
            delay = 1.0
            if ever_connected:
                self.reconnect_count += 1
            ever_connected = True
            self._event(f"port {device} @ {self.baudrate} baud open")
            if self.port == AUTO_PORT or first:
                self._remember(device)
            try:
                self._read_loop(ser, device, extractor, gate, first)
            except (serial.SerialException, OSError) as exc:
                self._event(f"{device} lost: {exc}")
                self._emit_state(DISCONNECTED, f"{device} lost - reconnecting")
            except Exception as exc:
                self._event(f"read error: {type(exc).__name__}: {exc}")
                self._emit_state(DISCONNECTED, f"read error - reconnecting")
            finally:
                if self._active_ser is ser:
                    self._active_ser = None
                self._safe_close(ser)
            if self._running:
                self._sleep(1.0)

        self._emit_state(DISCONNECTED, "stopped")

    def _read_loop(self, ser, device, extractor, gate, first: List[Telegram]):
        opened = time.monotonic()
        last_frame = None
        port_check = time.monotonic()
        waiting_notified = False

        def deliver(telegrams):
            nonlocal last_frame
            for telegram in telegrams:
                last_frame = time.monotonic()
                self.telegram_received.emit(telegram)
            if telegrams:
                note = "" if gate.verified or telegrams[-1].protocol != "SIG2" else " (checksum unverified)"
                self._emit_state(CONNECTED, f"{device} @ {self.baudrate}{note}")

        deliver(first)
        if not first:
            self._emit_state(CONNECTING, f"{device} open - waiting for telegrams")

        while self._running:
            deliver(self._drain(ser, extractor, gate))
            now = time.monotonic()
            reference = last_frame if last_frame is not None else opened
            silent_for = now - reference

            if silent_for > 3.0 and now - port_check > 2.0:
                port_check = now                       # adapter unplugged without a read error?
                if device not in {p.device for p in self._list_ports()}:
                    raise serial.SerialException(f"{device} disappeared")

            if silent_for > self.no_data_timeout:
                if self._bytes_seen and self._bad_frames:
                    detail = (f"{device}: receiving data but no valid ANAREX telegram "
                              f"- check baud rate ({self.baudrate}) and protocol (SIG1/SIG2)")
                else:
                    detail = (f"{device}: no data for {int(silent_for)} s - check cable and that the "
                              f"analyzer's COM set text output is ON")
                self._emit_state(NO_DATA, detail)
                if not waiting_notified:
                    self._event(detail)
                    waiting_notified = True
                if silent_for > max(3 * self.no_data_timeout, 30.0):
                    self._event(f"{device}: re-opening after {int(silent_for)} s of silence")
                    return
            else:
                waiting_notified = False
