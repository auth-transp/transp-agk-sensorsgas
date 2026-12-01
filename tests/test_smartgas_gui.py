"""Headless GUI smoke tests for the optional SmartGas integration (no hardware, offscreen Qt)."""
import csv
import json
import os
import shutil
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MPLBACKEND", "QtAgg")

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QMessageBox

from smartgas_protocol import build_sig2_frame, parse_telegram


class FakeThread(QObject):
    telegram_received = pyqtSignal(object)
    link_state_changed = pyqtSignal(str, str)
    port_identified = pyqtSignal(str, object)
    event_logged = pyqtSignal(str)
    last = None

    def __init__(self, **kw):
        super().__init__()
        self.kw = kw
        self.stopped = False

    def start(self):
        FakeThread.last = self

    def stop(self):
        self.stopped = True

    def isRunning(self):
        return False


def telegram(status=0, co2_pct=0.0602, co_ppm=25.98, sig2=True):
    head = (f"2025-06-10 11:21:23.272|ANAREX|V02.9| CO2|{co2_pct:011.4f}|Vol.%   "
            f"| CO|{co_ppm:011.4f}|ppm     ")
    if sig2:
        return parse_telegram(build_sig2_frame(head, status))
    return parse_telegram(f"[{head}]\r\n".encode("latin-1"))


@pytest.fixture
def window(tmp_path, monkeypatch):
    from test_mfc_gui import BASE_SETTINGS
    (tmp_path / "settings.json").write_text(json.dumps(BASE_SETTINGS), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for name in ("information", "warning", "critical", "question"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok))
    import smartgas_integration
    monkeypatch.setattr(smartgas_integration, "SmartGasThread", FakeThread)
    app = QApplication.instance() or QApplication([])
    from gui_app import MainWindow
    w = MainWindow()
    for timer in (w.plot_timer, w.log_timer, w.alarm_flash_timer):
        timer.stop()                                  # tests call plot_tick()/log_tick() explicitly
    w.show()
    app.processEvents()
    yield w, app, tmp_path
    w.close()
    w.deleteLater()
    app.processEvents()


def pump(app, n=3):
    for _ in range(n):
        app.processEvents()


def test_disabled_by_default_is_inert_and_logger_unchanged(window):
    w, app, tmp = window
    assert not w.sg.enabled
    assert w.chk_activate_sg.isHidden() and w.sg_card.isHidden() and w.lbl_status_sg.isHidden()
    assert not any(h.startswith("SG_") for h in w.logger.headers)
    w.plot_tick()
    assert w._sg_alarm is None and w.alarm_banner.isHidden()
    assert FakeThread.last is None or not w.sg.active


def test_enable_activate_plot_grouping_and_alarms(window):
    w, app, tmp = window
    w.cmb_plot_mode.setCurrentText("Separate Gas Plots")
    w.sg_panel.chk_enable.setChecked(True)
    pump(app)
    assert not w.chk_activate_sg.isHidden() and not w.sg_card.isHidden()

    w.chk_activate_sg.setChecked(True)
    assert w.sg.active and FakeThread.last is not None
    assert FakeThread.last.kw["port"] == "Auto" and FakeThread.last.kw["baudrate"] == 9600
    FakeThread.last.link_state_changed.emit("Connected", "COM5 @ 9600")
    FakeThread.last.telegram_received.emit(telegram(0))
    pump(app)
    w.plot_tick()
    pump(app)

    # same gas together, new gas separate: sensors are H2 (S1), CO (S2), O2 (S3); analyzer adds CO2 + CO
    groups = {tuple(keys) for _, keys in w.canvas.ax_gas_list}
    assert (2, "SG2") in groups                      # CO from sensor 2 and CO from analyzer overlaid
    assert ("SG1",) in groups                        # CO2 is new -> own chart
    assert len(w.canvas.ax_gas_list) == 4            # H2, CO(+SG), O2, CO2
    assert w._sg_alarm is None                       # status NORMAL

    # combined mode: one axis
    w.cmb_plot_mode.setCurrentText("Combined Gas Plot")
    w.plot_tick()
    assert len(w.canvas.ax_gas_list) == 1

    # warm-up -> amber banner, no beep requested
    FakeThread.last.telegram_received.emit(telegram(1))
    pump(app)
    w.plot_tick()
    assert w._sg_alarm[0] == "warn" and "WARM-UP" in w.alarm_banner.text() and not w._sg_alarm[2]
    assert "#ffb000" in w.alarm_banner.styleSheet() or "#ffd36b" in w.alarm_banner.styleSheet()
    assert "WARMUP" in w.sg_card.lbl_status.text().replace(" ", "")

    # error -> red + audio
    FakeThread.last.telegram_received.emit(telegram(2))
    pump(app)
    w.plot_tick()
    assert w._sg_alarm[0] == "error" and w._sg_alarm[2] and "ERROR" in w.alarm_banner.text()

    # recovery clears the banner
    FakeThread.last.telegram_received.emit(telegram(0))
    pump(app)
    w.plot_tick()
    assert w._sg_alarm is None and w.alarm_banner.isHidden()

    # link lost: data goes stale -> NO_DATA, series turn to NaN
    w.sg._last_rx -= 60
    w.plot_tick()
    assert w._sg_alarm[0] == "error" and "LINK LOST" in w.alarm_banner.text()
    assert w.sg.current_status()[0] == "NO_DATA"
    import math
    assert math.isnan(list(w.sg.history("SG1"))[-1])

    # history stays aligned with the time axis (matplotlib would raise otherwise)
    assert len(w.sg.history("SG1")) == len(w.times) == len(w.sg.history("SG2"))

    # deactivate removes the series and the chart
    w.chk_activate_sg.setChecked(False)
    w.plot_tick()
    assert not w.sg.series and FakeThread.last.stopped


def test_analyzer_channel_appearing_late_keeps_alignment(window):
    w, app, tmp = window
    w.sg_panel.chk_enable.setChecked(True)
    for _ in range(5):
        w.plot_tick()                                 # times accumulate before the analyzer shows up
    w.chk_activate_sg.setChecked(True)
    FakeThread.last.telegram_received.emit(telegram(0))
    pump(app)
    assert len(w.sg.history("SG1")) == len(w.times) == 5
    w.plot_tick()
    assert len(w.sg.history("SG1")) == len(w.times) == 6


def test_csv_contains_sg_columns_only_when_enabled(window):
    w, app, tmp = window
    csv_path = str(tmp / "log.csv")
    w.txt_filename.setText(csv_path)
    w.sg_panel.chk_enable.setChecked(True)
    w.chk_activate_sg.setChecked(True)
    FakeThread.last.telegram_received.emit(telegram(0))
    pump(app)
    w.chk_save.setChecked(True)
    assert w.is_saving
    w.log_tick()
    FakeThread.last.telegram_received.emit(telegram(1))
    pump(app)
    w.log_tick()
    w.sg._last_rx -= 60                               # link lost row
    w.log_tick()
    w.chk_save.setChecked(False)

    rows = list(csv.DictReader(open(csv_path, newline="")))
    assert len(rows) == 3
    assert rows[0]["SG_CH1_gas"] == "CO2" and rows[0]["SG_CH1_unit"] == "Vol.%"
    assert float(rows[0]["SG_CH1_ppm"]) == pytest.approx(602.0, abs=0.01)
    assert float(rows[0]["SG_CH1_raw"]) == pytest.approx(0.0602)
    assert rows[0]["SG_CH2_gas"] == "CO" and float(rows[0]["SG_CH2_ppm"]) == pytest.approx(25.98)
    assert rows[0]["SG_CH3_gas"] == "" and rows[0]["SG_CH3_ppm"] == "NaN"
    assert [r["SG_status"] for r in rows] == ["NORMAL", "WARMUP", "NO_DATA"]
    assert rows[2]["SG_CH1_ppm"] == "NaN"             # stale data is never logged as a reading
    assert rows[0]["S1_gas_ppb"] == "NaN"             # existing columns untouched


def test_existing_file_with_different_layout_is_refused(window):
    w, app, tmp = window
    csv_path = str(tmp / "old.csv")
    from data_logger import DataLogger
    old = DataLogger(csv_path)                        # classic header, no SG columns
    assert not any(h.startswith("SG_") for h in old.headers)
    w.txt_filename.setText(csv_path)
    w.sg_panel.chk_enable.setChecked(True)
    w.chk_save.setChecked(True)                       # must refuse (message boxes are stubbed)
    assert not w.is_saving and not w.chk_save.isChecked()
    # nothing was appended to the old file
    assert open(csv_path).read().count("\n") == 1


def test_settings_roundtrip_and_no_clobber_while_loading(window):
    w, app, tmp = window
    w.sg_panel.chk_enable.setChecked(True)
    w.sg_panel.cmb_baud.setCurrentText("19200")
    w.sg_panel.spin_timeout.setValue(15)
    FakeThread.last = None
    w.chk_activate_sg.setChecked(True)
    FakeThread.last.port_identified.emit("COM7", {"vid": 0x1A86, "pid": 0x7523, "serial": None, "port": "COM7"})
    pump(app)
    w.save_settings()
    saved = json.load(open(tmp / "settings.json"))
    assert saved["smartgas"]["enabled"] and saved["smartgas"]["baudrate"] == 19200
    assert saved["smartgas"]["no_data_timeout_s"] == 15
    assert saved["smartgas"]["identity"]["port"] == "COM7"
    assert saved["1"]["gas_type"] == "H2" and saved["pressure"]["1"]["adam_channel"] == 2   # rest intact

    w2_cfg = saved["smartgas"]
    from smartgas_ui import SmartGasPanel
    p = SmartGasPanel()
    p.apply_settings(w2_cfg)
    assert p.enabled and p.baudrate() == 19200 and p.identity["port"] == "COM7"

    # Unplugged manual port stays selected when refreshing available COM ports
    p.apply_settings({"port": "COM12"})
    p.set_ports(["COM3", "COM4"])
    assert p.current_port() == "COM12"

    # Toggling Plot channels updates the canvas immediately and persists
    w.sg_panel.chk_plot.setChecked(False)
    pump(app)
    assert not any(key == "SG1" or key == "SG2" for _, keys in w.canvas.ax_gas_list for key in keys)
    saved2 = json.load(open(tmp / "settings.json"))
    assert saved2["smartgas"]["plot"] is False


def test_all_settings_save_immediately_and_reload(window):
    w, app, tmp = window
    # Edit pressure calibration pairs and emit editingFinished (as Qt does on focus loss / Enter)
    p1 = w.pressure_configs[1]
    p1.txt_v_min.setText("0.5")
    p1.txt_p_min.setText("10.0")
    p1.txt_v_max.setText("4.5")
    p1.txt_p_max.setText("950.0")
    p1.txt_v_min.editingFinished.emit()
    p1.txt_p_min.editingFinished.emit()
    p1.txt_v_max.editingFinished.emit()
    p1.txt_p_max.editingFinished.emit()

    # Set axis limits & auto_y_scale
    w.txt_time_window.setText("120")
    w.txt_press_y_min.setText("0")
    w.txt_press_y_max.setText("1000")
    w.apply_axis_limits()
    pump(app)

    saved = json.load(open(tmp / "settings.json"))
    assert saved["pressure"]["1"]["v_min"] == pytest.approx(0.5)
    assert saved["pressure"]["1"]["p_min"] == pytest.approx(10.0)
    assert saved["pressure"]["1"]["v_max"] == pytest.approx(4.5)
    assert saved["pressure"]["1"]["p_max"] == pytest.approx(950.0)
    assert saved["auto_y_scale"] is False
    assert saved["axis_limits"]["time_window_s"] == pytest.approx(120.0)
    assert saved["axis_limits"]["press"] == [0.0, 1000.0]

    # Reload into a new MainWindow and verify every value is restored
    from gui_app import MainWindow
    w2 = MainWindow()
    for timer in (w2.plot_timer, w2.log_timer, w2.alarm_flash_timer):
        timer.stop()
    try:
        assert w2.pressure_configs[1].txt_v_min.text() == "0.5"
        assert w2.pressure_configs[1].txt_p_max.text() == "950.0"
        assert w2.auto_y_scale is False and not w2.chk_auto_y.isChecked()
        assert w2.txt_time_window.text() == "120.0"
        assert w2.manual_axis_limits["press"] == (0.0, 1000.0)
    finally:
        w2.close()
        w2.deleteLater()
        app.processEvents()


def test_inactive_pressure_and_membrapor_do_not_exclude_ch340(window):
    w, app, tmp = window
    from types import SimpleNamespace
    ch340 = SimpleNamespace(device="COM5", description="USB-SERIAL CH340",
                            hwid="USB VID:PID=1A86:7523", vid=0x1A86, pid=0x7523, serial_number=None)
    w.available_ports = {"COM5": ch340}
    w.pressure_configs[1].cmb_port.blockSignals(True)
    w.pressure_configs[1].cmb_port.addItem("COM5")
    w.pressure_configs[1].cmb_port.setCurrentText("COM5")
    w.pressure_configs[1].cmb_port.blockSignals(False)
    w.sensor_configs[3].cmb_port.blockSignals(True)
    w.sensor_configs[3].cmb_port.addItem("COM5")
    w.sensor_configs[3].cmb_port.setCurrentText("COM5")
    w.sensor_configs[3].cmb_port.blockSignals(False)

    w._refresh_sg_exclusions()
    assert "COM5" not in w._sg_excluded_ports()

    # Once pressure 1 is marked active, COM5 is excluded
    w.chk_activate_press[1].blockSignals(True)
    w.chk_activate_press[1].setChecked(True)
    w.chk_activate_press[1].blockSignals(False)
    w._refresh_sg_exclusions()
    assert "COM5" in w._sg_excluded_ports()
