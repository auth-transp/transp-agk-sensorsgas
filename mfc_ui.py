"""Qt widgets for the optional Sensirion SFC5500 MFCs (Settings tab, Dashboard controls, Sidebar card)."""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from mfc_driver import AUTO_PORT, DEFAULT_BAUDRATE

MFC_BAUD_RATES = ["9600", "19200", "38400", "57600", "115200"]
MFC_COLORS = {1: "#1f77b4", 2: "#e6550d"}


class MfcChannelSettingsPanel(QGroupBox):
    """Per-MFC configuration + timed flow program editor inside the MFC Settings tab."""

    connection_changed = pyqtSignal(int)
    calibration_changed = pyqtSignal(int, int)
    refresh_calibrations_requested = pyqtSignal(int)
    settings_changed = pyqtSignal()

    def __init__(self, mfc_id: int, parent=None):
        super().__init__(f"MFC {mfc_id} (Sensirion SFC5500)", parent)
        self.mfc_id = mfc_id
        self.identity = {}
        self._calibrations = []
        self._saved_cal_index = None
        self._loading = False

        layout = QVBoxLayout(self)

        # Row 1: Port, Baud, Serial Number
        grid = QGridLayout()
        grid.addWidget(QLabel("Port:"), 0, 0)
        self.cmb_port = QComboBox()
        self.cmb_port.addItem(AUTO_PORT)
        self.cmb_port.setMinimumWidth(100)
        self.cmb_port.setToolTip(
            "Auto discovers this SFC5500 by its device serial number across USB ports."
        )
        grid.addWidget(self.cmb_port, 0, 1)

        grid.addWidget(QLabel("Baud:"), 0, 2)
        self.cmb_baud = QComboBox()
        self.cmb_baud.addItems(MFC_BAUD_RATES)
        self.cmb_baud.setCurrentText(str(DEFAULT_BAUDRATE))
        grid.addWidget(self.cmb_baud, 0, 3)

        grid.addWidget(QLabel("Device SN:"), 1, 0)
        self.txt_serial = QLineEdit()
        self.txt_serial.setPlaceholderText("Auto-bound on connect")
        grid.addWidget(self.txt_serial, 1, 1, 1, 2)

        self.btn_clear_sn = QPushButton("Clear SN")
        self.btn_clear_sn.setToolTip("Clear bound serial number so Auto can bind to a new MFC")
        grid.addWidget(self.btn_clear_sn, 1, 3)

        # Row 2: Gas Calibration & Fullscale
        grid.addWidget(QLabel("Gas Calibration:"), 2, 0)
        self.cmb_cal = QComboBox()
        self.cmb_cal.addItem("Device active calibration", None)
        grid.addWidget(self.cmb_cal, 2, 1, 1, 2)

        self.btn_read_cal = QPushButton("Read Calibrations")
        grid.addWidget(self.btn_read_cal, 2, 3)

        grid.addWidget(QLabel("Fullscale (slpm):"), 3, 0)
        self.lbl_fullscale = QLabel("0.500 slpm (default)")
        self.lbl_fullscale.setStyleSheet("font-weight: bold; color: darkblue;")
        grid.addWidget(self.lbl_fullscale, 3, 1, 1, 3)

        layout.addLayout(grid)

        self.lbl_link = QLabel("Link: Not Active")
        self.lbl_link.setStyleSheet("color: gray; font-weight: bold;")
        self.lbl_link.setWordWrap(True)
        layout.addWidget(self.lbl_link)

        # Timed Flow Program editor
        prog_box = QGroupBox("Timed Flow Program (always ends at 0 slpm)")
        prog_layout = QVBoxLayout(prog_box)

        self.tbl_program = QTableWidget(0, 2)
        self.tbl_program.setHorizontalHeaderLabels(["Duration (min)", "Flow (slpm)"])
        self.tbl_program.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_program.setMinimumHeight(130)
        prog_layout.addWidget(self.tbl_program)

        btn_row = QHBoxLayout()
        self.btn_add_step = QPushButton("Add Step")
        self.btn_del_step = QPushButton("Remove Step")
        self.btn_clear_prog = QPushButton("Clear")
        btn_row.addWidget(self.btn_add_step)
        btn_row.addWidget(self.btn_del_step)
        btn_row.addWidget(self.btn_clear_prog)
        btn_row.addStretch()
        prog_layout.addLayout(btn_row)

        self.lbl_prog_summary = QLabel("0 steps · 0.0 min total (ends at 0.000 slpm)")
        self.lbl_prog_summary.setStyleSheet("color: gray; font-size: 11px;")
        prog_layout.addWidget(self.lbl_prog_summary)

        layout.addWidget(prog_box)

        # Signals
        self.cmb_port.currentTextChanged.connect(self._on_conn_changed)
        self.cmb_baud.currentTextChanged.connect(self._on_conn_changed)
        self.txt_serial.editingFinished.connect(self._on_conn_changed)
        self.btn_clear_sn.clicked.connect(self._clear_serial)
        self.cmb_cal.currentIndexChanged.connect(self._on_cal_selected)
        self.btn_read_cal.clicked.connect(lambda: self.refresh_calibrations_requested.emit(self.mfc_id))
        self.btn_add_step.clicked.connect(self._add_step)
        self.btn_del_step.clicked.connect(self._remove_selected_step)
        self.btn_clear_prog.clicked.connect(self._clear_steps)
        self.tbl_program.itemChanged.connect(self._on_program_edited)

    # ------------------------------------------------------------------ helpers
    def _on_conn_changed(self, *_args):
        if not self._loading:
            self.connection_changed.emit(self.mfc_id)
            self.settings_changed.emit()

    def _clear_serial(self):
        self.txt_serial.clear()
        self.identity = {}
        self.connection_changed.emit(self.mfc_id)
        self.settings_changed.emit()

    def _on_cal_selected(self, _idx):
        if self._loading:
            return
        cal_idx = self.cmb_cal.currentData()
        self._saved_cal_index = cal_idx
        if cal_idx is not None:
            self.calibration_changed.emit(self.mfc_id, int(cal_idx))
        self.settings_changed.emit()

    def _add_step(self, duration_min=5.0, flow_slpm=0.1):
        self._loading = True
        try:
            row = self.tbl_program.rowCount()
            self.tbl_program.insertRow(row)
            self.tbl_program.setItem(row, 0, QTableWidgetItem(f"{float(duration_min):.2f}".rstrip("0").rstrip(".") or "0"))
            self.tbl_program.setItem(row, 1, QTableWidgetItem(f"{float(flow_slpm):.3f}"))
        finally:
            self._loading = False
        self._update_program_summary()
        self.settings_changed.emit()

    def _remove_selected_step(self):
        row = self.tbl_program.currentRow()
        if row < 0 and self.tbl_program.rowCount() > 0:
            row = self.tbl_program.rowCount() - 1
        if row >= 0:
            self.tbl_program.removeRow(row)
            self._update_program_summary()
            self.settings_changed.emit()

    def _clear_steps(self):
        self.tbl_program.setRowCount(0)
        self._update_program_summary()
        self.settings_changed.emit()

    def _on_program_edited(self, _item):
        if self._loading:
            return
        self._update_program_summary()
        self.settings_changed.emit()

    def program_steps(self):
        steps = []
        for row in range(self.tbl_program.rowCount()):
            dur_item = self.tbl_program.item(row, 0)
            flow_item = self.tbl_program.item(row, 1)
            try:
                dur = float((dur_item.text() if dur_item else "0").strip().replace(",", "."))
                flow = max(0.0, float((flow_item.text() if flow_item else "0").strip().replace(",", ".")))
            except ValueError:
                continue
            if dur > 0.0:
                steps.append({"duration_min": dur, "flow_slpm": flow})
        return steps

    def _update_program_summary(self):
        steps = self.program_steps()
        total_min = sum(s["duration_min"] for s in steps)
        self.lbl_prog_summary.setText(
            f"{len(steps)} step(s) · {total_min:.2f} min total (always ends at 0.000 slpm)"
        )

    def current_port(self):
        text = self.cmb_port.currentText().strip()
        return text or AUTO_PORT

    def baudrate(self):
        try:
            return int(self.cmb_baud.currentText())
        except ValueError:
            return DEFAULT_BAUDRATE

    def set_ports(self, devices):
        current = self.current_port()
        self.cmb_port.blockSignals(True)
        self.cmb_port.clear()
        self.cmb_port.addItem(AUTO_PORT)
        for device in devices:
            self.cmb_port.addItem(device)
        if current and current != AUTO_PORT and current not in devices:
            self.cmb_port.addItem(current)
        idx = self.cmb_port.findText(current)
        self.cmb_port.setCurrentIndex(idx if idx >= 0 else 0)
        self.cmb_port.blockSignals(False)

    def set_calibrations(self, calibrations, active_index=None):
        self._calibrations = list(calibrations or [])
        target = active_index if active_index is not None else self._saved_cal_index
        self.cmb_cal.blockSignals(True)
        self.cmb_cal.clear()
        if not self._calibrations:
            self.cmb_cal.addItem("Device active calibration", None)
        else:
            for c in self._calibrations:
                label = f"{c['index']}: {c['gas']} ({c['fullscale']:.4g} {c['unit']})"
                self.cmb_cal.addItem(label, c["index"])
            if target is not None:
                pos = self.cmb_cal.findData(int(target))
                if pos >= 0:
                    self.cmb_cal.setCurrentIndex(pos)
        self.cmb_cal.blockSignals(False)

    def set_link(self, text, color="gray"):
        self.lbl_link.setText(f"Link: {text}")
        self.lbl_link.setStyleSheet(f"color: {color}; font-weight: bold;")

    def settings_dict(self):
        return {
            "port": self.current_port(),
            "baudrate": self.baudrate(),
            "serial_number": self.txt_serial.text().strip(),
            "calibration_index": self.cmb_cal.currentData() if self.cmb_cal.currentData() is not None else self._saved_cal_index,
            "calibrations": self._calibrations,
            "identity": self.identity,
            "program": self.program_steps(),
        }

    def apply_settings(self, cfg):
        if not isinstance(cfg, dict):
            return
        self._loading = True
        try:
            self.identity = dict(cfg.get("identity") or {})
            if "port" in cfg:
                p = str(cfg["port"] or AUTO_PORT)
                if self.cmb_port.findText(p) < 0:
                    self.cmb_port.addItem(p)
                self.cmb_port.setCurrentText(p)
            if "baudrate" in cfg:
                self.cmb_baud.setCurrentText(str(cfg["baudrate"]))
            if "serial_number" in cfg:
                self.txt_serial.setText(str(cfg["serial_number"] or ""))
            self._saved_cal_index = cfg.get("calibration_index")
            if cfg.get("calibrations"):
                self.set_calibrations(cfg["calibrations"], self._saved_cal_index)
            self.tbl_program.setRowCount(0)
            for step in cfg.get("program") or ():
                row = self.tbl_program.rowCount()
                self.tbl_program.insertRow(row)
                self.tbl_program.setItem(row, 0, QTableWidgetItem(str(step.get("duration_min", 0))))
                self.tbl_program.setItem(row, 1, QTableWidgetItem(f"{float(step.get('flow_slpm', 0.0)):.3f}"))
        finally:
            self._loading = False
        self._update_program_summary()


class MfcSettingsTab(QWidget):
    """Dedicated Settings tab for the two Sensirion SFC5500 MFCs."""

    enabled_changed = pyqtSignal(bool)
    settings_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        layout = QVBoxLayout(inner)

        top_box = QGroupBox("Sensirion SFC5500 Mass Flow Controllers (optional)")
        top_layout = QHBoxLayout(top_box)
        self.chk_enable = QCheckBox("Enable Sensirion SFC5500 MFCs (2x USB SHDLC)")
        self.chk_enable.setStyleSheet("font-weight: bold;")
        top_layout.addWidget(self.chk_enable)

        self.chk_plot_flow = QCheckBox("Plot Flow History")
        self.chk_plot_flow.setChecked(True)
        top_layout.addWidget(self.chk_plot_flow)

        self.chk_deviation_alarm = QCheckBox("Flow Deviation Alarm")
        self.chk_deviation_alarm.setChecked(True)
        top_layout.addWidget(self.chk_deviation_alarm)

        self.chk_audio_alarm = QCheckBox("Audio Alarm")
        self.chk_audio_alarm.setChecked(True)
        top_layout.addWidget(self.chk_audio_alarm)
        top_layout.addStretch()
        layout.addWidget(top_box)

        self.body = QWidget()
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 0, 0)

        panels_row = QHBoxLayout()
        self.panels = {
            1: MfcChannelSettingsPanel(1),
            2: MfcChannelSettingsPanel(2),
        }
        panels_row.addWidget(self.panels[1])
        panels_row.addWidget(self.panels[2])
        body_layout.addLayout(panels_row)

        note = QLabel(
            "Safety: Activating an MFC connects and holds flow at 0.000 slpm. Flow starts only when "
            "Run or Run Program is enabled on the Main Dashboard, and resets to 0.000 slpm when stopped or closed."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: gray; font-size: 11px;")
        body_layout.addWidget(note)

        layout.addWidget(self.body)
        layout.addStretch()
        self.body.setVisible(False)

        scroll.setWidget(inner)
        outer.addWidget(scroll)

        self.chk_enable.toggled.connect(self._on_enable_toggled)
        self.chk_plot_flow.toggled.connect(lambda _: self.settings_changed.emit())
        self.chk_deviation_alarm.toggled.connect(lambda _: self.settings_changed.emit())
        self.chk_audio_alarm.toggled.connect(lambda _: self.settings_changed.emit())
        for panel in self.panels.values():
            panel.settings_changed.connect(self.settings_changed.emit)

    def _on_enable_toggled(self, checked):
        self.body.setVisible(checked)
        self.enabled_changed.emit(checked)
        self.settings_changed.emit()

    @property
    def enabled(self):
        return self.chk_enable.isChecked()

    def set_ports(self, devices):
        for panel in self.panels.values():
            panel.set_ports(devices)

    def settings_dict(self):
        return {
            "enabled": self.enabled,
            "plot_flow": self.chk_plot_flow.isChecked(),
            "deviation_alarm": self.chk_deviation_alarm.isChecked(),
            "audio_enabled": self.chk_audio_alarm.isChecked(),
            "1": self.panels[1].settings_dict(),
            "2": self.panels[2].settings_dict(),
        }

    def apply_settings(self, cfg):
        if not isinstance(cfg, dict):
            return
        if "plot_flow" in cfg:
            self.chk_plot_flow.setChecked(bool(cfg["plot_flow"]))
        if "deviation_alarm" in cfg:
            self.chk_deviation_alarm.setChecked(bool(cfg["deviation_alarm"]))
        if "audio_enabled" in cfg:
            self.chk_audio_alarm.setChecked(bool(cfg["audio_enabled"]))
        for idx in (1, 2):
            if str(idx) in cfg:
                self.panels[idx].apply_settings(cfg[str(idx)])
        if "enabled" in cfg:
            self.chk_enable.setChecked(bool(cfg["enabled"]))


class MfcDashboardBar(QGroupBox):
    """Compact Main Dashboard controls for activating MFCs, setting flow, and running/programs."""

    def __init__(self, parent=None):
        super().__init__("MFC Flow Controls (slpm)", parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)

        self.chk_activate = {}
        self.lbl_status = {}
        self.spin_setpoint = {}
        self.btn_run = {}
        self.btn_program = {}
        self.lbl_prog_state = {}

        for idx in (1, 2):
            if idx == 2:
                sep = QLabel("|")
                sep.setStyleSheet("color: #aaa; font-weight: bold; font-size: 14px;")
                layout.addWidget(sep)

            chk = QCheckBox(f"Activate MFC{idx}")
            chk.setStyleSheet("font-weight: bold;")
            self.chk_activate[idx] = chk
            layout.addWidget(chk)

            lbl = QLabel("Not Active")
            lbl.setStyleSheet("color: gray; font-weight: bold;")
            self.lbl_status[idx] = lbl
            layout.addWidget(lbl)

            layout.addWidget(QLabel("Set:"))
            spin = QDoubleSpinBox()
            spin.setDecimals(3)
            spin.setRange(0.0, 5.0)
            spin.setSingleStep(0.01)
            spin.setValue(0.0)
            spin.setSuffix(" slpm")
            spin.setKeyboardTracking(False)
            spin.setFixedWidth(98)
            self.spin_setpoint[idx] = spin
            layout.addWidget(spin)

            btn_run = QPushButton("Run")
            btn_run.setCheckable(True)
            btn_run.setEnabled(False)
            btn_run.setFixedWidth(74)
            self.btn_run[idx] = btn_run
            layout.addWidget(btn_run)

            btn_prog = QPushButton("Program")
            btn_prog.setCheckable(True)
            btn_prog.setEnabled(False)
            btn_prog.setFixedWidth(74)
            self.btn_program[idx] = btn_prog
            layout.addWidget(btn_prog)

            lbl_prog = QLabel("")
            lbl_prog.setStyleSheet("color: #005a9e; font-size: 11px;")
            self.lbl_prog_state[idx] = lbl_prog
            layout.addWidget(lbl_prog)

        layout.addStretch()

    def set_run_visual(self, mfc_id: int, running: bool):
        btn = self.btn_run[mfc_id]
        if running:
            btn.setText("Running")
            btn.setStyleSheet("background-color: #1b8a2e; color: white; font-weight: bold;")
        else:
            btn.setText("Run")
            btn.setStyleSheet("")


class MfcLiveCard(QGroupBox):
    """Right-sidebar live flow readout card for both MFCs."""

    def __init__(self, parent=None):
        super().__init__("MFC Flow (slpm)", parent)
        layout = QVBoxLayout(self)
        self.lbl_mfc = {}
        for idx in (1, 2):
            lbl = QLabel(f"MFC{idx}: --")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(f"font-size: 14px; font-weight: bold; color: {MFC_COLORS[idx]};")
            self.lbl_mfc[idx] = lbl
            layout.addWidget(lbl)
