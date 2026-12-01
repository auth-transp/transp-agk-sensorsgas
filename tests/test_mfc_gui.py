"""Headless GUI tests for optional Sensirion SFC5500 MFC integration."""
import csv
import json
import os
import shutil

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MPLBACKEND", "QtAgg")

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QApplication, QMessageBox, QTableWidgetItem


class FakeMfcThread(QObject):
    reading_received = pyqtSignal(dict)
    link_state_changed = pyqtSignal(str, str)
    device_info_received = pyqtSignal(dict)
    error_occurred = pyqtSignal(str)
    instances = {}

    def __init__(self, mfc_id, **kw):
        super().__init__()
        self.mfc_id = mfc_id
        self.kw = kw
        self.running_cmd = False
        self.setpoint_cmd = 0.0
        self.stopped = False
        self.zeroed_on_close = False
        FakeMfcThread.instances[mfc_id] = self

    def start(self):
        pass

    def stop(self):
        self.stopped = True

    def isRunning(self):
        return False

    def set_flow_command(self, running, setpoint_slpm):
        self.running_cmd = bool(running)
        self.setpoint_cmd = float(setpoint_slpm)

    def request_calibration(self, index):
        self.requested_cal = index

    def request_refresh_calibrations(self):
        pass

    def force_zero_and_close(self):
        self.running_cmd = False
        self.setpoint_cmd = 0.0
        self.zeroed_on_close = True


BASE_SETTINGS = {
    "csv_filename": "log.csv",
    "log_frequency": "1 s",
    "plot_mode": "Separate Gas Plots",
    "auto_y_scale": True,
    "1": {"serial_number": "A1", "brand": "ECSense", "gas_type": "H2", "plot_gas": True, "plot_temp": False, "plot_hum": False},
    "2": {"serial_number": "A2", "brand": "ECSense", "gas_type": "CO", "plot_gas": True, "plot_temp": False, "plot_hum": False},
    "3": {"serial_number": "A3", "brand": "Membrapor", "gas_type": "O2", "plot_gas": True, "plot_temp": False, "plot_hum": False,
          "adam_model": "ADAM-4019+", "adam_channel": 1, "base_val": 0.9, "max_val": 12.0, "max_gas": 10000.0},
    "pressure": {
        "1": {"port": "", "adam_model": "ADAM-4019+", "adam_channel": 2, "v_min": 0.6, "p_min": 0.0, "v_max": 2.0, "p_max": 750.0,
              "alarm_enabled": True, "alarm_high": 200.0, "alarm_low": 4.0, "audio_enabled": True, "plot_press": True},
        "2": {"port": "", "adam_model": "ADAM-4019+", "adam_channel": 3, "v_min": 0.0, "p_min": 0.0, "v_max": 10.0, "p_max": 2000.0,
              "alarm_enabled": True, "alarm_high": 1800.0, "alarm_low": 50.0, "audio_enabled": True, "plot_press": True},
    },
    "smartgas": {"enabled": False, "port": "Auto", "baudrate": 9600, "no_data_timeout_s": 10, "plot": True, "audio_enabled": True, "identity": {}},
    "mfc": {"enabled": False, "plot_flow": True, "deviation_alarm": True, "audio_enabled": True,
            "1": {"port": "Auto", "baudrate": 115200, "serial_number": "", "calibration_index": None, "calibrations": [], "identity": {}, "program": []},
            "2": {"port": "Auto", "baudrate": 115200, "serial_number": "", "calibration_index": None, "calibrations": [], "identity": {}, "program": []}},
}


@pytest.fixture
def window(tmp_path, monkeypatch):
    FakeMfcThread.instances.clear()
    (tmp_path / "settings.json").write_text(json.dumps(BASE_SETTINGS), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for name in ("information", "warning", "critical", "question"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok))
    import mfc_integration
    monkeypatch.setattr(mfc_integration, "MfcThread", FakeMfcThread)
    app = QApplication.instance() or QApplication([])
    from gui_app import MainWindow
    w = MainWindow()
    for timer in (w.plot_timer, w.log_timer, w.alarm_flash_timer):
        timer.stop()
    w.show()
    app.processEvents()
    yield w, app, tmp_path
    w.close()
    w.deleteLater()
    app.processEvents()


def pump(app, n=3):
    for _ in range(n):
        app.processEvents()


def test_mfc_disabled_by_default_is_inert(window):
    w, app, _ = window
    assert not w.mfc.enabled
    assert w.mfc_bar.isHidden() and w.mfc_card.isHidden()
    assert not any(h.startswith("MFC") for h in w.logger.headers)
    w.plot_tick()
    assert w.canvas.ax_flow is None


def test_mfc_flow_plot_program_alarm_and_csv_zero_when_not_running(window):
    w, app, tmp = window
    w.mfc_tab.chk_enable.setChecked(True)
    pump(app)
    assert not w.mfc_bar.isHidden() and not w.mfc_card.isHidden()

    # Configure a timed program on MFC 1: 0.05 min (3s) @ 0.2 slpm, then ends at 0 slpm
    p1 = w.mfc_tab.panels[1]
    p1._add_step(0.05, 0.200)
    pump(app)

    # Activate MFC1 and MFC2
    w.mfc_bar.chk_activate[1].setChecked(True)
    w.mfc_bar.chk_activate[2].setChecked(True)
    pump(app)
    th1 = FakeMfcThread.instances[1]
    th2 = FakeMfcThread.instances[2]

    th1.link_state_changed.emit("Connected", "COM10 (SN SFC-111)")
    th1.device_info_received.emit({
        "serial_number": "SFC-111", "port": "COM10", "gas": "N2", "fullscale_slpm": 0.5,
        "calibrations": [{"index": 0, "gas": "N2", "fullscale": 0.5, "unit": "slm"}],
        "calibration_index": 0, "identity": {"port": "COM10"},
    })
    th2.link_state_changed.emit("Connected", "COM11 (SN SFC-222)")
    th2.device_info_received.emit({
        "serial_number": "SFC-222", "port": "COM11", "gas": "CO2", "fullscale_slpm": 0.5,
        "calibrations": [{"index": 0, "gas": "CO2", "fullscale": 0.5, "unit": "slm"}],
        "calibration_index": 0, "identity": {"port": "COM11"},
    })
    pump(app)

    # Start MFC1 manual flow at 0.25 slpm; leave MFC2 NOT running
    w.mfc_bar.spin_setpoint[1].setValue(0.25)
    w.mfc_bar.btn_run[1].setChecked(True)
    assert th1.running_cmd and th1.setpoint_cmd == pytest.approx(0.25)
    assert not th2.running_cmd

    th1.reading_received.emit({
        "flow_slpm": 0.248, "setpoint_slpm": 0.25, "running": True,
        "gas": "N2", "fullscale_slpm": 0.5, "serial_number": "SFC-111", "port": "COM10",
    })
    th2.reading_received.emit({
        "flow_slpm": 0.002, "setpoint_slpm": 0.0, "running": False,
        "gas": "CO2", "fullscale_slpm": 0.5, "serial_number": "SFC-222", "port": "COM11",
    })
    pump(app)
    w.plot_tick()

    # Shared Flow chart appears alongside bottom charts with both MFC series and 4-decimal readout
    assert w.canvas.ax_flow is not None
    assert ("flow", 1) in w._lines and ("flow", 2) in w._lines
    assert len(w.mfc.historical_flow[1]) == len(w.times) == 1
    assert "0.2480 slpm" in w.mfc_card.lbl_mfc[1].text()
    assert "Set: 0.2500" in w.mfc_card.lbl_mfc[1].text()

    # CSV logging: MFC1 logs measured flow; MFC2 (not running) logs 0.0000
    csv_path = str(tmp / "mfc_log.csv")
    w.txt_filename.setText(csv_path)
    w.chk_save.setChecked(True)
    assert w.is_saving
    w.log_tick()
    w.chk_save.setChecked(False)

    rows = list(csv.DictReader(open(csv_path, newline="")))
    assert len(rows) == 1
    assert rows[0]["MFC1_gas"] == "N2"
    assert float(rows[0]["MFC1_setpoint_slpm"]) == pytest.approx(0.25)
    assert float(rows[0]["MFC1_flow_slpm"]) == pytest.approx(0.248)
    assert float(rows[0]["MFC2_setpoint_slpm"]) == 0.0
    assert float(rows[0]["MFC2_flow_slpm"]) == 0.0

    # Flow deviation alarm after >5s when measured deviates significantly from setpoint
    w.mfc._setpoint_changed_at[1] -= 10.0
    th1.reading_received.emit({
        "flow_slpm": 0.01, "setpoint_slpm": 0.25, "running": True,
        "gas": "N2", "fullscale_slpm": 0.5, "serial_number": "SFC-111", "port": "COM10",
    })
    pump(app)
    w.plot_tick()
    assert w._mfc_alarm is not None and w._mfc_alarm[0] == "warn"
    assert "FLOW DEVIATION" in w.alarm_banner.text()

    # Start timed program on MFC1, then fast-forward past its 3s duration -> auto returns to 0
    w.mfc_bar.btn_program[1].setChecked(True)
    assert w.mfc.programs[1] is not None and th1.setpoint_cmd == pytest.approx(0.2)
    w.mfc.programs[1].started_at -= 10.0
    w.plot_tick()
    assert w.mfc.programs[1] is None
    assert not w.mfc_bar.btn_run[1].isChecked()
    assert not th1.running_cmd and th1.setpoint_cmd == 0.0

    # Flow axis limits persist in settings.json
    w.txt_flow_y_min.setText("0")
    w.txt_flow_y_max.setText("0.5")
    w.apply_axis_limits()
    saved = json.load(open(tmp / "settings.json"))
    assert saved["axis_limits"]["flow"] == [0.0, 0.5]
    assert saved["mfc"]["enabled"] is True
    assert saved["mfc"]["1"]["program"] == [{"duration_min": 0.05, "flow_slpm": 0.2}]
