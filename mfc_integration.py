"""Controller gluing the Sensirion SFC5500 MFCs to MainWindow, plotting, alarms, and logging."""
from __future__ import annotations

import math
import time
from collections import deque

import numpy as np
from PyQt6.QtCore import QObject
from PyQt6.QtWidgets import QMessageBox

from mfc_driver import (
    CONNECTED,
    DISCONNECTED,
    ERROR_STATE,
    FlowProgramRunner,
    MfcThread,
)


class MfcController(QObject):
    def __init__(self, window, settings_tab, dashboard_bar, live_card):
        super().__init__(window)
        self.window = window
        self.settings_tab = settings_tab
        self.bar = dashboard_bar
        self.card = live_card

        self.threads = {1: None, 2: None}
        self._lingering = []
        self.active = {1: False, 2: False}
        self.running = {1: False, 2: False}
        self.programs = {1: None, 2: None}
        self.latest = {1: None, 2: None}
        self.last_rx = {1: None, 2: None}
        self.link_state = {1: ("Not Active", ""), 2: ("Not Active", "")}
        self.fullscale = {1: 0.5, 2: 0.5}
        self.gas_name = {1: "", 2: ""}
        self.historical_flow = {1: deque(), 2: deque()}
        self._setpoint_changed_at = {1: 0.0, 2: 0.0}
        self._last_setpoint = {1: 0.0, 2: 0.0}

        self._apply_visibility()

        settings_tab.enabled_changed.connect(self._on_enabled_changed)
        settings_tab.settings_changed.connect(self._on_settings_changed)

        for idx in (1, 2):
            panel = settings_tab.panels[idx]
            panel.connection_changed.connect(self._restart_if_active)
            panel.calibration_changed.connect(self._on_calibration_changed)
            panel.refresh_calibrations_requested.connect(self._on_refresh_calibrations)

            self.bar.chk_activate[idx].toggled.connect(
                lambda checked, m=idx: self._on_activate_toggled(m, checked)
            )
            self.bar.spin_setpoint[idx].valueChanged.connect(
                lambda val, m=idx: self._on_setpoint_changed(m, val)
            )
            self.bar.btn_run[idx].toggled.connect(
                lambda checked, m=idx: self._on_run_toggled(m, checked)
            )
            self.bar.btn_program[idx].toggled.connect(
                lambda checked, m=idx: self._on_program_toggled(m, checked)
            )

    @property
    def enabled(self):
        return self.settings_tab.enabled

    @property
    def any_active(self):
        return any(self.active.values())

    def _apply_visibility(self):
        on = self.enabled
        self.bar.setVisible(on)
        self.card.setVisible(on)

    def _on_enabled_changed(self, enabled):
        if not enabled:
            for idx in (1, 2):
                if self.active[idx]:
                    self.bar.chk_activate[idx].setChecked(False)
        self._apply_visibility()
        self.window._force_layout_rebuild()

    def _on_settings_changed(self):
        for idx in (1, 2):
            has_steps = bool(self.settings_tab.panels[idx].program_steps())
            self.bar.btn_program[idx].setEnabled(self.active[idx] and has_steps)
        self.window._force_layout_rebuild()
        self.window.save_settings()

    def _on_calibration_changed(self, mfc_id: int, cal_idx: int):
        th = self.threads.get(mfc_id)
        if th is not None and self.active[mfc_id]:
            th.request_calibration(cal_idx)

    def _on_refresh_calibrations(self, mfc_id: int):
        th = self.threads.get(mfc_id)
        if th is not None and self.active[mfc_id]:
            th.request_refresh_calibrations()

    # ------------------------------------------------------------------ activate / start / stop
    def _on_activate_toggled(self, mfc_id: int, checked: bool):
        if checked:
            self._start_mfc(mfc_id)
        else:
            self._stop_mfc(mfc_id)
        self.window._refresh_sg_exclusions()
        self.window._force_layout_rebuild()

    def _restart_if_active(self, mfc_id: int):
        if self.active.get(mfc_id):
            self._stop_mfc(mfc_id)
            self._start_mfc(mfc_id)

    def _excluded_ports_for(self, mfc_id: int):
        excluded = set(self.window._sg_excluded_ports())
        if getattr(self.window, "sg", None) and self.window.sg.active:
            ident_port = (self.window.sg.panel.identity or {}).get("port")
            if ident_port:
                excluded.add(ident_port)
        other = 2 if mfc_id == 1 else 1
        other_info = self.latest.get(other)
        if self.active.get(other) and other_info and other_info.get("port"):
            excluded.add(other_info["port"])
        other_ident = self.settings_tab.panels[other].identity or {}
        if self.active.get(other) and other_ident.get("port"):
            excluded.add(other_ident["port"])
        return excluded

    def _start_mfc(self, mfc_id: int):
        self._stop_mfc(mfc_id)
        self.window._refresh_sg_exclusions()
        panel = self.settings_tab.panels[mfc_id]
        self.active[mfc_id] = True
        self.running[mfc_id] = False
        self.programs[mfc_id] = None
        self.latest[mfc_id] = None
        self.last_rx[mfc_id] = None

        cal_idx = panel.cmb_cal.currentData()
        if cal_idx is None:
            cal_idx = panel._saved_cal_index

        th = MfcThread(
            mfc_id=mfc_id,
            port=panel.current_port(),
            baudrate=panel.baudrate(),
            expected_serial=panel.txt_serial.text().strip(),
            calibration_index=cal_idx,
            identity=panel.identity,
            exclude_ports=lambda m=mfc_id: self._excluded_ports_for(m),
            parent=None,
        )
        th.reading_received.connect(lambda data, m=mfc_id: self._on_reading(m, data))
        th.link_state_changed.connect(lambda st, det, m=mfc_id: self._on_link_state(m, st, det))
        th.device_info_received.connect(lambda info, m=mfc_id: self._on_device_info(m, info))
        th.error_occurred.connect(lambda err: print(f"[MFC] {err}"))
        self.threads[mfc_id] = th
        th.start()

        self.bar.btn_run[mfc_id].setEnabled(True)
        self.bar.btn_program[mfc_id].setEnabled(bool(panel.program_steps()))
        self.bar.set_run_visual(mfc_id, False)
        self._set_status_label(mfc_id, "Connecting", "orange")
        panel.set_link("connecting...", "orange")

    def _stop_mfc(self, mfc_id: int):
        self.running[mfc_id] = False
        self.programs[mfc_id] = None
        self.bar.btn_program[mfc_id].blockSignals(True)
        self.bar.btn_program[mfc_id].setChecked(False)
        self.bar.btn_program[mfc_id].blockSignals(False)
        self.bar.btn_run[mfc_id].blockSignals(True)
        self.bar.btn_run[mfc_id].setChecked(False)
        self.bar.btn_run[mfc_id].blockSignals(False)
        self.bar.set_run_visual(mfc_id, False)
        self.bar.btn_run[mfc_id].setEnabled(False)
        self.bar.btn_program[mfc_id].setEnabled(False)
        self.bar.lbl_prog_state[mfc_id].setText("")

        th, self.threads[mfc_id] = self.threads[mfc_id], None
        if th is not None:
            for sig in (th.reading_received, th.link_state_changed,
                        th.device_info_received, th.error_occurred):
                try:
                    sig.disconnect()
                except TypeError:
                    pass
            th.stop()
            if th.isRunning():
                self._lingering.append(th)
            self._lingering = [t for t in self._lingering if t.isRunning()]

        self.active[mfc_id] = False
        self.latest[mfc_id] = None
        self.last_rx[mfc_id] = None
        self.link_state[mfc_id] = ("Not Active", "")
        self._set_status_label(mfc_id, "Not Active", "gray")
        self.settings_tab.panels[mfc_id].set_link("Not Active", "gray")
        self.card.lbl_mfc[mfc_id].setText(f"MFC{mfc_id}: --")

    def shutdown(self):
        for idx in (1, 2):
            th = self.threads.get(idx)
            if th is not None:
                th.force_zero_and_close()
            self._stop_mfc(idx)

    # ------------------------------------------------------------------ user flow controls
    def _apply_command(self, mfc_id: int, running: bool, setpoint_slpm: float):
        self.running[mfc_id] = bool(running)
        sp = max(0.0, float(setpoint_slpm)) if running else 0.0
        if not running or abs(sp - self._last_setpoint[mfc_id]) > 1e-6:
            self._last_setpoint[mfc_id] = sp
            self._setpoint_changed_at[mfc_id] = time.monotonic()
        th = self.threads.get(mfc_id)
        if th is not None:
            th.set_flow_command(running, sp)
        self.bar.set_run_visual(mfc_id, running)

    def _on_setpoint_changed(self, mfc_id: int, value: float):
        if self.running[mfc_id] and self.programs[mfc_id] is None:
            self._apply_command(mfc_id, True, value)

    def _on_run_toggled(self, mfc_id: int, checked: bool):
        if checked:
            if self.programs[mfc_id] is not None:
                self.programs[mfc_id] = None
                self.bar.btn_program[mfc_id].blockSignals(True)
                self.bar.btn_program[mfc_id].setChecked(False)
                self.bar.btn_program[mfc_id].blockSignals(False)
                self.bar.lbl_prog_state[mfc_id].setText("")
            self._apply_command(mfc_id, True, self.bar.spin_setpoint[mfc_id].value())
        else:
            if self.programs[mfc_id] is not None:
                self.programs[mfc_id] = None
                self.bar.btn_program[mfc_id].blockSignals(True)
                self.bar.btn_program[mfc_id].setChecked(False)
                self.bar.btn_program[mfc_id].blockSignals(False)
                self.bar.lbl_prog_state[mfc_id].setText("Stopped (0 slpm)")
            self._apply_command(mfc_id, False, 0.0)

    def _on_program_toggled(self, mfc_id: int, checked: bool):
        panel = self.settings_tab.panels[mfc_id]
        if checked:
            steps = panel.program_steps()
            if not steps:
                self.bar.btn_program[mfc_id].blockSignals(True)
                self.bar.btn_program[mfc_id].setChecked(False)
                self.bar.btn_program[mfc_id].blockSignals(False)
                QMessageBox.information(
                    self.window,
                    f"MFC{mfc_id} Program",
                    f"Add at least one timed step for MFC {mfc_id} in the MFC Settings tab.",
                )
                return
            runner = FlowProgramRunner(steps)
            runner.start()
            self.programs[mfc_id] = runner
            still, sp, state_txt = runner.evaluate()
            self.bar.btn_run[mfc_id].blockSignals(True)
            self.bar.btn_run[mfc_id].setChecked(still)
            self.bar.btn_run[mfc_id].blockSignals(False)
            self.bar.spin_setpoint[mfc_id].setValue(sp)
            self.bar.lbl_prog_state[mfc_id].setText(state_txt)
            self._apply_command(mfc_id, still, sp)
        else:
            self.programs[mfc_id] = None
            self.bar.btn_run[mfc_id].blockSignals(True)
            self.bar.btn_run[mfc_id].setChecked(False)
            self.bar.btn_run[mfc_id].blockSignals(False)
            self.bar.lbl_prog_state[mfc_id].setText("Stopped (0 slpm)")
            self._apply_command(mfc_id, False, 0.0)

    # ------------------------------------------------------------------ thread callbacks
    def _set_status_label(self, mfc_id: int, text: str, color: str):
        lbl = self.bar.lbl_status[mfc_id]
        lbl.setText(text)
        lbl.setStyleSheet(f"color: {color}; font-weight: bold;")

    def _on_link_state(self, mfc_id: int, state: str, detail: str):
        self.link_state[mfc_id] = (state, detail)
        color = {
            CONNECTED: "green",
            ERROR_STATE: "red",
            DISCONNECTED: "red" if self.active[mfc_id] and detail else "gray",
        }.get(state, "orange")
        self._set_status_label(mfc_id, state, color)
        self.settings_tab.panels[mfc_id].set_link(
            f"{state} - {detail}" if detail else state, color
        )

    def _on_device_info(self, mfc_id: int, info: dict):
        panel = self.settings_tab.panels[mfc_id]
        sn = info.get("serial_number", "")
        fs = float(info.get("fullscale_slpm", 0.5) or 0.5)
        gas = info.get("gas", "")
        self.fullscale[mfc_id] = fs
        self.gas_name[mfc_id] = gas

        panel._loading = True
        try:
            if sn and not panel.txt_serial.text().strip():
                panel.txt_serial.setText(sn)
            panel.identity = dict(info.get("identity") or {})
            panel.lbl_fullscale.setText(f"{fs:.3f} slpm ({gas})")
            if info.get("calibrations"):
                panel.set_calibrations(info["calibrations"], info.get("calibration_index"))
        finally:
            panel._loading = False

        self.bar.spin_setpoint[mfc_id].setMaximum(max(0.1, fs))
        self.window.save_settings()
        self.window._refresh_sg_exclusions()
        self.window._force_layout_rebuild()

    def _on_reading(self, mfc_id: int, data: dict):
        self.latest[mfc_id] = data
        self.last_rx[mfc_id] = time.monotonic()
        if data.get("gas"):
            self.gas_name[mfc_id] = data["gas"]
        if data.get("fullscale_slpm"):
            self.fullscale[mfc_id] = float(data["fullscale_slpm"])

    # ------------------------------------------------------------------ plotting, alarms, logging
    def plot_enabled(self) -> bool:
        return self.enabled and self.settings_tab.chk_plot_flow.isChecked() and self.any_active

    def tick(self):
        """Advance active timed programs, extend flow plot history, and update sidebar card."""
        now = time.monotonic()
        for idx in (1, 2):
            runner = self.programs.get(idx)
            if runner is not None and self.active[idx]:
                still, sp, state_txt = runner.evaluate(now)
                self.bar.lbl_prog_state[idx].setText(state_txt)
                if still:
                    self.bar.spin_setpoint[idx].blockSignals(True)
                    self.bar.spin_setpoint[idx].setValue(sp)
                    self.bar.spin_setpoint[idx].blockSignals(False)
                    self._apply_command(idx, True, sp)
                else:
                    # Program finished -> always zero at the end
                    self.programs[idx] = None
                    self.bar.btn_program[idx].blockSignals(True)
                    self.bar.btn_program[idx].setChecked(False)
                    self.bar.btn_program[idx].blockSignals(False)
                    self.bar.btn_run[idx].blockSignals(True)
                    self.bar.btn_run[idx].setChecked(False)
                    self.bar.btn_run[idx].blockSignals(False)
                    self.bar.spin_setpoint[idx].blockSignals(True)
                    self.bar.spin_setpoint[idx].setValue(0.0)
                    self.bar.spin_setpoint[idx].blockSignals(False)
                    self._apply_command(idx, False, 0.0)

            data = self.latest.get(idx)
            fresh = self.active[idx] and data is not None and (self.last_rx[idx] is not None) and (now - self.last_rx[idx] <= 5.0)
            if fresh:
                flow = float(data["flow_slpm"])
                sp = float(data["setpoint_slpm"])
                gas = data.get("gas") or self.gas_name[idx] or "Gas"
                self.historical_flow[idx].append(flow)
                tag = "PROG" if self.programs[idx] is not None else ("RUN" if self.running[idx] else "IDLE")
                self.card.lbl_mfc[idx].setText(
                    f"MFC{idx} ({gas}): {flow:.4f} slpm\n(Set: {sp:.4f} · {tag})"
                )
            else:
                self.historical_flow[idx].append(np.nan)
                if self.active[idx]:
                    self.card.lbl_mfc[idx].setText(f"MFC{idx}: {self.link_state[idx][0]}")
                else:
                    self.card.lbl_mfc[idx].setText(f"MFC{idx}: --")

    def clear_history(self):
        for idx in (1, 2):
            self.historical_flow[idx].clear()

    def alarm(self):
        """Return None or (level, text, wants_audio)."""
        if not self.enabled:
            return None
        now = time.monotonic()
        audio_pref = self.settings_tab.chk_audio_alarm.isChecked()
        errors = []
        warns = []

        for idx in (1, 2):
            if not self.active[idx]:
                continue
            st, det = self.link_state[idx]
            if st in (DISCONNECTED, ERROR_STATE):
                errors.append(f"⚠️ MFC{idx} LINK LOST: {det or st}")
                continue
            data = self.latest.get(idx)
            if self.last_rx[idx] is not None and (now - self.last_rx[idx]) > 5.0:
                errors.append(f"⚠️ MFC{idx} NO DATA (>5 s)")
                continue

            if (
                self.settings_tab.chk_deviation_alarm.isChecked()
                and self.running[idx]
                and data is not None
                and (now - self._setpoint_changed_at[idx]) >= 5.0
            ):
                sp = float(data.get("setpoint_slpm", 0.0))
                meas = float(data.get("flow_slpm", 0.0))
                fs = max(0.1, self.fullscale[idx])
                if sp > 0.01 and abs(meas - sp) > max(0.02, 0.10 * fs):
                    warns.append(
                        f"⚠️ MFC{idx} FLOW DEVIATION: {meas:.3f} vs set {sp:.3f} slpm (check gas supply)"
                    )

        if errors:
            return "error", " | ".join(errors + warns), audio_pref
        if warns:
            return "warn", " | ".join(warns), audio_pref
        return None

    def log_snapshot(self):
        """Return dict for DataLogger. If an MFC is not running, flow and setpoint are 0.0."""
        now = time.monotonic()
        out = {}
        for idx in (1, 2):
            data = self.latest.get(idx)
            fresh = (
                self.active[idx]
                and self.running[idx]
                and data is not None
                and self.last_rx[idx] is not None
                and (now - self.last_rx[idx]) <= 5.0
            )
            gas = (data.get("gas") if data else None) or self.gas_name[idx] or ""
            if fresh:
                flow = float(data["flow_slpm"])
                sp = float(data["setpoint_slpm"])
            else:
                flow = 0.0
                sp = 0.0
            out[idx] = {
                "gas": gas,
                "setpoint_slpm": 0.0 if math.isnan(sp) else sp,
                "flow_slpm": 0.0 if math.isnan(flow) else flow,
            }
        return out
