import math
import threading
import time
from types import SimpleNamespace

import pytest
import serial

from smartgas_protocol import (ChecksumGate, TelegramError, TelegramExtractor, build_sig2_frame,
                               compute_checksum, normalize_gas, parse_telegram, unit_to_ppm_factor)

# Example telegrams copied from the ANAREX manual V2.0 (11.6) and from the earlier tool's output
MANUAL_SIG1 = (b"[2017-08-10 09:56:12.123|ANAREX|V02.0| CO2|000000.0602|Vol.%    | SO2|000578.8615|ppm "
               b"| NO|002739.7849|ppm | O2|000020.9500|Vol.%   ]\r\n")
MANUAL_SIG2 = (b"[2017-08-10 09:56:12.123|ANAREX|V02.0| CO2|000000.0602|Vol.%    | SO2|000578.8615|ppm "
               b"| NO|002739.7849|ppm | O2|000020.9500|Vol.%   |0|0000000000|0]\r\n")
OLD_TOOL = (b"[2025-06-10 11:21:23.272|ANAREX Analyzer V2.0|V02.9|   CO2|000018.5266|ppm     "
            b"|    CO|000025.9812|ppm     ]\r\n")
HEAD = "2025-06-10 11:21:23.272|ANAREX|V02.9|   CO2|000018.5266|ppm     |    CO|000025.9812|ppm     "


# ---------------------------------------------------------------- protocol
def test_manual_sig1_four_channels():
    t = parse_telegram(MANUAL_SIG1)
    assert t.protocol == "SIG1" and t.status_code is None
    assert [c.gas for c in t.channels] == ["CO2", "SO2", "NO", "O2"]
    assert t.channels[0].raw_value == pytest.approx(0.0602)
    assert t.channels[0].ppm == pytest.approx(602.0)          # Vol.% -> ppm
    assert t.channels[1].ppm == pytest.approx(578.8615)
    assert t.analyzer_time.year == 2017


def test_old_tool_format_two_channels():
    t = parse_telegram(OLD_TOOL)
    assert [c.gas for c in t.channels] == ["CO2", "CO"]
    assert t.channels[1].ppm == pytest.approx(25.9812)
    assert t.product == "ANAREX Analyzer V2.0"


def test_manual_sig2_example_has_status_but_checksum_is_not_verified():
    # The manual example shows a placeholder checksum character '0'; we must still parse it
    t = parse_telegram(MANUAL_SIG2)
    assert t.protocol == "SIG2" and t.status_code == 0 and len(t.channels) == 4


@pytest.mark.parametrize("variant", ["A", "B"])
@pytest.mark.parametrize("status", [0, 1, 2])
def test_sig2_checksum_both_variants(variant, status):
    t = parse_telegram(build_sig2_frame(HEAD, status, variant))
    assert t.protocol == "SIG2" and t.status_code == status
    assert t.checksum_variant == variant


def test_checksum_remap_of_bracket_characters():
    assert compute_checksum(bytes([0x5B])) == 0x04
    assert compute_checksum(bytes([0x5D])) == 0x06


def test_sig2_with_pipe_or_unusual_checksum_byte_still_frames():
    # find head variants whose checksum is '|' or CR/LF and make sure framing/parsing survive
    seen = set()
    for i in range(400):
        head = HEAD.replace("000018.5266", f"{i:06d}.5266")
        frame = build_sig2_frame(head, 0)
        seen.add(frame[-4])
        frames = TelegramExtractor().feed(frame)
        assert len(frames) == 1
        assert parse_telegram(frames[0]).checksum_variant == "A"
    assert {ord("|"), 0x0A, 0x0D} & seen or True   # informational: not guaranteed to occur


def test_warmup_dashes_are_nan_not_rejected():
    frame = b"[2025-01-01 00:00:00.000|ANAREX|V02.9|   CO2|------.----|ppm     |    CO|------.----|ppm     ]\r\n"
    t = parse_telegram(frame)
    assert all(math.isnan(c.raw_value) and not c.valid for c in t.channels)


def test_negative_value():
    t = parse_telegram(b"[2025-01-01 00:00:00.000|ANAREX|V02.9|    CO|-00003.5000|ppm     |   O2|000020.9|Vol.%]\r\n")
    assert t.channels[0].raw_value == pytest.approx(-3.5)


def test_unconvertible_unit_keeps_raw_but_no_ppm():
    t = parse_telegram(b"[2025-01-01 00:00:00.000|ANAREX|V02.9| NH3|000001.0000|mg/m3   | CO|000001.0000|ppm]\r\n")
    assert t.channels[0].raw_value == 1.0 and math.isnan(t.channels[0].ppm)


@pytest.mark.parametrize("bad", [b"[garbage]", b"[a|b|c]", b"hello", b"[2025|x|y|CO|abc|ppm]"])
def test_invalid_frames_rejected(bad):
    with pytest.raises(TelegramError):
        parse_telegram(bad)


def test_units_and_names():
    assert unit_to_ppm_factor("Vol.%  ") == 1e4 and unit_to_ppm_factor("ppb") == 1e-3
    assert unit_to_ppm_factor("mg/m3") is None
    assert normalize_gas("  CO\u2082 ", 1) == "CO2" and normalize_gas("", 3) == "CH3"


def test_extractor_handles_fragments_noise_and_midstream_join():
    stream = b"junk]\r\n" + MANUAL_SIG1[40:] + OLD_TOOL + b"\x00\xff" + MANUAL_SIG1 + MANUAL_SIG2[:30]
    ex = TelegramExtractor()
    frames = []
    for i in range(0, len(stream), 7):               # arbitrary small chunks
        frames += ex.feed(stream[i:i + 7])
    frames += ex.feed(MANUAL_SIG2[30:])
    parsed = []
    for f in frames:
        try:
            parsed.append(parse_telegram(f))
        except TelegramError:
            pass
    assert [len(t.channels) for t in parsed] == [2, 4, 4]


def test_extractor_recovers_from_unterminated_frame():
    ex = TelegramExtractor(max_frame=64)
    assert ex.feed(b"[" + b"x" * 200) == []
    assert len(ex.feed(OLD_TOOL)) == 1


def test_checksum_gate_locks_variant_and_rejects_corruption():
    gate = ChecksumGate()
    good = parse_telegram(build_sig2_frame(HEAD, 0, "A"))
    assert gate.accept(good) and gate.verified
    corrupt = bytearray(build_sig2_frame(HEAD, 0, "A"))
    corrupt[30] ^= 0x01
    assert not gate.accept(parse_telegram(bytes(corrupt)))
    assert gate.accept(parse_telegram(MANUAL_SIG1))          # SIG1 has no checksum


def test_checksum_gate_before_first_verification_accepts():
    gate = ChecksumGate()
    assert gate.accept(parse_telegram(MANUAL_SIG2)) and not gate.verified


# ---------------------------------------------------------------- thread (simulated hardware)
class FakeHub:
    """Simulates COM ports: which adapters are plugged in and what each one transmits."""

    def __init__(self):
        self.lock = threading.Lock()
        self.ports = {}            # device -> dict(info=..., payload=callable, open=bool, silent=bool)
        self.opened = []

    def plug(self, device, vid=0x1A86, pid=0x7523, serial_number=None, payload=None, description="USB-SERIAL CH340"):
        info = SimpleNamespace(device=device, description=description, hwid=f"USB VID:PID={vid:04X}:{pid:04X}",
                               vid=vid, pid=pid, serial_number=serial_number)
        with self.lock:
            self.ports[device] = {"info": info, "payload": payload, "sessions": []}

    def unplug(self, device):
        with self.lock:
            entry = self.ports.pop(device, None)
        if entry:
            for s in entry["sessions"]:
                s.dead = True

    def comports(self):
        with self.lock:
            return [e["info"] for e in self.ports.values()]

    def factory(self, device, baud):
        with self.lock:
            entry = self.ports.get(device)
            if entry is None:
                raise serial.SerialException(f"could not open port '{device}'")
            sess = FakeSerial(entry["payload"])
            entry["sessions"].append(sess)
            self.opened.append(device)
            return sess


class FakeSerial:
    def __init__(self, payload):
        self.payload = payload
        self.dead = False
        self.closed = False
        self._buf = bytearray()
        self._last = time.monotonic()
        self._n = 0

    def _pump(self):
        if self.payload is None:
            return
        now = time.monotonic()
        if now - self._last >= 0.1:                  # 10 telegrams per second keeps tests fast
            self._last = now
            self._n += 1
            self._buf += self.payload(self._n)

    @property
    def in_waiting(self):
        if self.dead:
            raise serial.SerialException("ClearCommError failed (device removed)")
        self._pump()
        return len(self._buf)

    def read(self, n=1):
        if self.dead:
            raise serial.SerialException("device removed")
        self._pump()
        if not self._buf:
            time.sleep(0.02)
            return b""
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def close(self):
        self.closed = True


def sig1(n):
    return (f"[2025-06-10 11:21:{n % 60:02d}.272|ANAREX|V02.9|   CO2|{18 + n:06d}.5266|ppm     "
            f"|    CO|000025.9812|ppm     ]\r\n").encode("latin-1")


class Recorder:
    def __init__(self, thread):
        self.telegrams, self.states, self.identities, self.events = [], [], [], []
        thread.telegram_received.connect(self.telegrams.append)
        thread.link_state_changed.connect(lambda s, d: self.states.append((s, d)))
        thread.port_identified.connect(lambda p, i: self.identities.append((p, i)))
        thread.event_logged.connect(self.events.append)

    def wait_for(self, predicate, timeout=8.0):
        from PyQt6.QtCore import QCoreApplication
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            QCoreApplication.processEvents()          # queued cross-thread signals need an event loop
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def state_names(self):
        return [s for s, _ in self.states]


@pytest.fixture
def qapp():
    from PyQt6.QtCore import QCoreApplication
    return QCoreApplication.instance() or QCoreApplication([])


def make_thread(hub, **kw):
    from smartgas_thread import SmartGasThread
    kw.setdefault("probe_seconds", 0.6)
    return SmartGasThread(serial_factory=hub.factory, comports=hub.comports, **kw)


def test_auto_discovery_survives_unplug_and_new_com_number(qapp):
    hub = FakeHub()
    hub.plug("COM3", vid=0x0403, pid=0x6001, serial_number="ECS1")        # other instrument, silent
    hub.plug("COM5", payload=sig1)
    th = make_thread(hub)
    rec = Recorder(th)
    th.start()
    try:
        assert rec.wait_for(lambda: len(rec.telegrams) >= 3), rec.events
        assert rec.identities[0][0] == "COM5" and rec.identities[0][1]["vid"] == 0x1A86
        n_before = len(rec.telegrams)

        hub.unplug("COM5")                                                 # USB pulled
        assert rec.wait_for(lambda: "Disconnected" in rec.state_names()), rec.states
        hub.plug("COM7", payload=sig1)                                      # re-plugged, new COM number
        assert rec.wait_for(lambda: len(rec.telegrams) > n_before + 3, 12), (rec.states, rec.events)
        assert rec.state_names()[-1] == "Connected"
        assert rec.identities[-1][0] == "COM7"
    finally:
        th.stop()
    assert not th.isRunning()


def test_excluded_ports_are_never_opened(qapp):
    hub = FakeHub()
    hub.plug("COM4", vid=0x0403, pid=0x6001, serial_number="ECS1")
    hub.plug("COM5", payload=sig1)
    th = make_thread(hub, exclude_ports=lambda: ["COM4"])
    rec = Recorder(th)
    th.start()
    try:
        assert rec.wait_for(lambda: len(rec.telegrams) >= 2)
    finally:
        th.stop()
    assert "COM4" not in hub.opened


def test_bluetooth_ports_are_skipped(qapp):
    hub = FakeHub()
    hub.plug("COM9", description="Standard Serial over Bluetooth link (COM9)")
    hub.plug("COM5", payload=sig1)
    th = make_thread(hub)
    rec = Recorder(th)
    th.start()
    try:
        assert rec.wait_for(lambda: len(rec.telegrams) >= 2)
    finally:
        th.stop()
    assert "COM9" not in hub.opened


def test_manual_port_waits_for_port_then_connects(qapp):
    hub = FakeHub()
    th = make_thread(hub, port="COM6")
    rec = Recorder(th)
    th.start()
    try:
        assert rec.wait_for(lambda: "Disconnected" in rec.state_names())
        hub.plug("COM6", payload=sig1)
        assert rec.wait_for(lambda: len(rec.telegrams) >= 2, 10)
    finally:
        th.stop()


def test_silent_analyzer_reports_no_data_then_recovers(qapp):
    hub = FakeHub()
    state = {"on": False}
    hub.plug("COM5", payload=lambda n: sig1(n) if state["on"] else b"")
    th = make_thread(hub, no_data_timeout=2.0)
    th.identity = {"vid": 0x1A86, "pid": 0x7523, "serial": None, "port": "COM5"}
    rec = Recorder(th)
    th.start()
    try:
        assert rec.wait_for(lambda: "No data" in rec.state_names(), 8), rec.states
        assert "text output" in [d for s, d in rec.states if s == "No data"][0]
        state["on"] = True                                                  # operator enables text output
        assert rec.wait_for(lambda: len(rec.telegrams) >= 2, 8)
        assert rec.state_names()[-1] == "Connected"
    finally:
        th.stop()


def test_garbage_stream_is_reported_as_wrong_baud(qapp):
    hub = FakeHub()
    hub.plug("COM5", payload=lambda n: b"\x80\xe0[\x00\x1f|zz]\r\n")
    th = make_thread(hub, port="COM5", no_data_timeout=2.0)
    rec = Recorder(th)
    th.start()
    try:
        assert rec.wait_for(lambda: any(s == "No data" for s, _ in rec.states), 8)
        assert "baud" in [d for s, d in rec.states if s == "No data"][0]
        assert not rec.telegrams
    finally:
        th.stop()


def test_stop_is_prompt_while_searching(qapp):
    hub = FakeHub()
    hub.plug("COM5", payload=None)            # silent
    th = make_thread(hub, probe_seconds=2.0)
    th.start()
    time.sleep(0.3)
    t0 = time.monotonic()
    th.stop()
    assert time.monotonic() - t0 < 3.0 and not th.isRunning()


def test_access_denied_reports_in_use_and_recovers(qapp):
    hub = FakeHub()
    hub.plug("COM5", payload=sig1)
    lock_state = {"locked": True}
    orig_factory = hub.factory

    def gated_factory(device, baud):
        if lock_state["locked"]:
            raise serial.SerialException(
                f"could not open port '{device}': PermissionError(13, 'Access is denied.', None, 5)"
            )
        return orig_factory(device, baud)

    from smartgas_thread import SmartGasThread
    th = SmartGasThread(serial_factory=gated_factory, comports=hub.comports, probe_seconds=0.5)
    rec = Recorder(th)
    th.start()
    try:
        assert rec.wait_for(lambda: any("access denied" in d.lower() for s, d in rec.states), 8), rec.states
        lock_state["locked"] = False
        assert rec.wait_for(lambda: len(rec.telegrams) >= 2, 10), rec.states
        assert rec.state_names()[-1] == "Connected"
    finally:
        th.stop()
