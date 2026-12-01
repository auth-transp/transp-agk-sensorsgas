"""Qt widgets for the optional SmartGas ANAREX analyzer (settings panel + live sidebar card)."""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QGroupBox, QHBoxLayout, QLabel, QSpinBox,
                             QVBoxLayout, QWidget)

from smartgas_thread import AUTO_PORT

BAUD_RATES = ["2400", "4800", "9600", "19200", "38400", "57600", "115200"]

STATUS_COLORS = {
    "ok": "#1b8a2e",       # green
    "warn": "#c77700",     # amber
    "error": "#c00000",    # red
    "idle": "#808080",     # grey
}


class SmartGasPanel(QGroupBox):
    """Settings-tab group. Everything inside is hidden until the user opts in."""
    enabled_changed = pyqtSignal(bool)
    connection_settings_changed = pyqtSignal()
    display_settings_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__("SmartGas ANAREX Analyzer (optional)", parent)
        self.identity = {}                   # remembered USB adapter {"vid","pid","serial","port"}

        outer = QVBoxLayout(self)
        self.chk_enable = QCheckBox("Use a SmartGas ANAREX analyzer (RS232 serial)")
        self.chk_enable.setStyleSheet("font-weight: bold;")
        outer.addWidget(self.chk_enable)

        self.body = QWidget()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Port:"))
        self.cmb_port = QComboBox()
        self.cmb_port.addItem(AUTO_PORT)
        self.cmb_port.setMinimumWidth(110)
        self.cmb_port.setToolTip("Auto re-detects the analyzer after the USB adapter is re-plugged, "
                                 "even if Windows assigns a different COM number.")
        row1.addWidget(self.cmb_port)
        row1.addWidget(QLabel("Baud:"))
        self.cmb_baud = QComboBox()
        self.cmb_baud.addItems(BAUD_RATES)
        self.cmb_baud.setCurrentText("9600")
        row1.addWidget(self.cmb_baud)
        row1.addWidget(QLabel("Link-lost alarm after (s):"))
        self.spin_timeout = QSpinBox()
        self.spin_timeout.setRange(3, 120)
        self.spin_timeout.setValue(10)
        row1.addWidget(self.spin_timeout)
        row1.addStretch()
        body.addLayout(row1)

        row2 = QHBoxLayout()
        self.chk_plot = QCheckBox("Plot channels")
        self.chk_plot.setChecked(True)
        self.chk_audio = QCheckBox("Audio alarm on error / link lost")
        self.chk_audio.setChecked(True)
        row2.addWidget(self.chk_plot)
        row2.addWidget(self.chk_audio)
        row2.addStretch()
        body.addLayout(row2)

        self.lbl_link = QLabel("Link: not active")
        self.lbl_link.setStyleSheet("color: gray; font-weight: bold;")
        self.lbl_link.setWordWrap(True)
        body.addWidget(self.lbl_link)

        self.lbl_info = QLabel("Analyzer: --")
        self.lbl_info.setStyleSheet("color: darkblue; font-style: italic;")
        self.lbl_info.setWordWrap(True)
        body.addWidget(self.lbl_info)

        self.lbl_event = QLabel("")
        self.lbl_event.setStyleSheet("color: gray;")
        self.lbl_event.setWordWrap(True)
        body.addWidget(self.lbl_event)

        hint = QLabel(
            "On the analyzer: System set \u2192 COM set \u2192 text output ON (RS232 9600 8N1). "
            "Select protocol SIG2 there to receive warm-up / error status; with SIG1 (default) "
            "the analyzer sends no status and only link loss and invalid readings can be flagged."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray; font-size: 11px;")
        body.addWidget(hint)

        outer.addWidget(self.body)
        self.body.setVisible(False)

        self.chk_enable.toggled.connect(self._on_enable_toggled)
        self.cmb_port.currentTextChanged.connect(lambda _: self.connection_settings_changed.emit())
        self.cmb_baud.currentTextChanged.connect(lambda _: self.connection_settings_changed.emit())
        self.spin_timeout.valueChanged.connect(lambda _: self.connection_settings_changed.emit())
        self.chk_plot.toggled.connect(lambda _: self.display_settings_changed.emit())
        self.chk_audio.toggled.connect(lambda _: self.display_settings_changed.emit())

    # -- state ---------------------------------------------------------------
    def _on_enable_toggled(self, checked):
        self.body.setVisible(checked)
        self.enabled_changed.emit(checked)

    @property
    def enabled(self):
        return self.chk_enable.isChecked()

    def current_port(self):
        text = self.cmb_port.currentText().strip()
        return text if text else AUTO_PORT

    def baudrate(self):
        try:
            return int(self.cmb_baud.currentText())
        except ValueError:
            return 9600

    def set_ports(self, devices):
        current = self.current_port()
        self.cmb_port.blockSignals(True)
        self.cmb_port.clear()
        self.cmb_port.addItem(AUTO_PORT)
        for device in devices:
            self.cmb_port.addItem(device)
        if current and current != AUTO_PORT and current not in devices:
            self.cmb_port.addItem(current)               # keep saved manual port if currently unplugged
        index = self.cmb_port.findText(current)
        self.cmb_port.setCurrentIndex(index if index >= 0 else 0)
        self.cmb_port.blockSignals(False)

    # -- status display --------------------------------------------------------
    def set_link(self, text, level):
        self.lbl_link.setText(f"Link: {text}")
        self.lbl_link.setStyleSheet(f"color: {STATUS_COLORS.get(level, 'gray')}; font-weight: bold;")

    def set_info(self, text):
        self.lbl_info.setText(f"Analyzer: {text}")

    def set_event(self, text):
        self.lbl_event.setText(text)

    # -- persistence -----------------------------------------------------------
    def settings_dict(self):
        return {
            "enabled": self.enabled,
            "port": self.current_port(),
            "baudrate": self.baudrate(),
            "no_data_timeout_s": self.spin_timeout.value(),
            "plot": self.chk_plot.isChecked(),
            "audio_enabled": self.chk_audio.isChecked(),
            "identity": self.identity,
        }

    def apply_settings(self, cfg):
        if not isinstance(cfg, dict):
            return
        self.identity = dict(cfg.get("identity") or {})
        if "port" in cfg:
            if self.cmb_port.findText(str(cfg["port"])) < 0:
                self.cmb_port.addItem(str(cfg["port"]))      # keep a saved COM port selectable
            self.cmb_port.setCurrentText(str(cfg["port"]))
        if "baudrate" in cfg:
            self.cmb_baud.setCurrentText(str(cfg["baudrate"]))
        if "no_data_timeout_s" in cfg:
            self.spin_timeout.setValue(int(cfg["no_data_timeout_s"]))
        if "plot" in cfg:
            self.chk_plot.setChecked(bool(cfg["plot"]))
        if "audio_enabled" in cfg:
            self.chk_audio.setChecked(bool(cfg["audio_enabled"]))
        if "enabled" in cfg:
            self.chk_enable.setChecked(bool(cfg["enabled"]))


class SmartGasLiveCard(QGroupBox):
    """Sidebar card on the dashboard: status badge + one line per analyzer channel."""

    def __init__(self, parent=None):
        super().__init__("SmartGas ANAREX", parent)
        self._layout = QVBoxLayout(self)
        self.lbl_status = QLabel("INACTIVE")
        self.lbl_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._layout.addWidget(self.lbl_status)
        self.lbl_channels = QLabel("--")
        self.lbl_channels.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_channels.setStyleSheet("font-size: 14px; font-weight: bold;")
        self._layout.addWidget(self.lbl_channels)
        self.lbl_detail = QLabel("")
        self.lbl_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_detail.setWordWrap(True)
        self.lbl_detail.setStyleSheet("color: gray; font-size: 10px;")
        self._layout.addWidget(self.lbl_detail)
        self.set_status("INACTIVE", "idle", flash_on=False)

    def set_status(self, text, level, flash_on=False):
        color = STATUS_COLORS.get(level, "gray")
        if level in ("warn", "error") and flash_on:
            style = f"background-color: {color}; color: white;"
        else:
            style = f"color: {color};"
        self.lbl_status.setText(text.replace("_", " "))
        self.lbl_status.setStyleSheet(f"font-weight: bold; font-size: 13px; padding: 3px; "
                                      f"border: 2px solid {color}; border-radius: 4px; {style}")

    def set_channels(self, lines):
        self.lbl_channels.setText("\n".join(lines) if lines else "--")

    def set_detail(self, text):
        self.lbl_detail.setText(text)
