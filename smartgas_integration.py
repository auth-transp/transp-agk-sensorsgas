"""
Glue between the SmartGas ANAREX analyzer and the main window.

Everything SmartGas-specific that the main window needs lives here, so the main app only has a few
small hooks (all of them no-ops while the optional analyzer is disabled).
"""
import math
import time
from collections import deque

import numpy as np
from PyQt6.QtCore import QObject

from smartgas_thread import SmartGasThread

SG_COLORS = ['#d62728', '#17becf', '#8c564b', '#e377c2', '#7f7f7f']

# status text -> level
LEVEL_OF = {
    'NORMAL': 'ok', 'OK': 'ok',
    'WARMUP': 'warn', 'NO_VALUES': 'warn',
    'ERROR': 'error', 'NO_DATA': 'error',
}


class SgSeries:
    def __init__(self, channel, species, prefill):
        self.channel = channel
        self.key = f"SG{channel}"
        self.species = species
        self.color = SG_COLORS[(channel - 1) % len(SG_COLORS)]
        self.hist = deque([np.nan] * prefill)

    @property
    def label(self):
        return f"SG CH{self.channel} ({self.species})"


class SmartGasController(QObject):
    def __init__(self, window, panel, chk_activate, lbl_status, card):
        super().__init__(window)
        self.window = window
        self.panel = panel
        self.chk_activate = chk_activate
        self.lbl_status = lbl_status
        self.card = card

        self.thread = None
        self._lingering = []
        self.active = False
        self.series = {}                 # key -> SgSeries
        self.last_telegram = None
        self._last_rx = None             # time.monotonic() of last valid telegram
        self._activated_at = 0.0
        self._intervals = deque(maxlen=8)
        self._link_state = ('', '')
        self._flash = False

        self._apply_visibility()
        panel.enabled_changed.connect(self._on_enabled_changed)
        panel.connection_settings_changed.connect(self._restart_if_active)
        panel.display_settings_changed.connect(self._on_display_settings_changed)
        chk_activate.toggled.connect(self._on_activate_toggled)

    # ------------------------------------------------------------------ enable / activate
    @property
    def enabled(self):
        return self.panel.enabled

    def _apply_visibility(self):
        on = self.enabled
        self.chk_activate.setVisible(on)
        self.lbl_status.setVisible(on)
        self.card.setVisible(on)

    def _on_enabled_changed(self, enabled):
        if not enabled and self.active:
            self.chk_activate.setChecked(False)          # -> _on_activate_toggled(False)
        self._apply_visibility()
        self.window._force_layout_rebuild()
        self.window.save_settings()

    def _on_activate_toggled(self, checked):
        if checked:
            self._start()
        else:
            self._stop()
        self.window._force_layout_rebuild()

    def _restart_if_active(self):
        if self.active:
            self._stop()
            self._start()
        self.window.save_settings()

    def _on_display_settings_changed(self):
        self.window._force_layout_rebuild()
        self.window.save_settings()

    def _start(self):
        self._stop()
        self.window._refresh_sg_exclusions()
        self.series.clear()
        self.last_telegram = None
        self._last_rx = None
        self._intervals.clear()
        self._activated_at = time.monotonic()
        self.active = True
        self.thread = SmartGasThread(
            port=self.panel.current_port(),
            baudrate=self.panel.baudrate(),
            identity=self.panel.identity,
            exclude_ports=self.window._sg_excluded_ports,
            no_data_timeout=self.panel.spin_timeout.value(),
            parent=None,
        )
        self.thread.telegram_received.connect(self._on_telegram)
        self.thread.link_state_changed.connect(self._on_link_state)
        self.thread.port_identified.connect(self._on_identified)
        self.thread.event_logged.connect(self.panel.set_event)
        self.thread.start()
        self._set_status_label("Searching", "orange")
        self.panel.set_link("searching for analyzer...", "idle")

    def _stop(self):
        thread, self.thread = self.thread, None
        if thread is not None:
            for sig in (thread.telegram_received, thread.link_state_changed,
                        thread.port_identified, thread.event_logged):
                try:
                    sig.disconnect()
                except TypeError:
                    pass
            thread.stop()
            if thread.isRunning():                       # never drop a QThread that is still running
                self._lingering.append(thread)
            self._lingering = [t for t in self._lingering if t.isRunning()]
        was_active, self.active = self.active, False
        self.last_telegram = None
        self._last_rx = None
        self.series.clear()
        if was_active or not self.enabled:
            self._set_status_label("Not Active", "gray")
            self.panel.set_link("not active", "idle")
            self.card.set_status("INACTIVE", "idle")
            self.card.set_channels([])
            self.card.set_detail("")

    def shutdown(self):
        self._stop()

    def _set_status_label(self, text, color):
        self.lbl_status.setText(text)
        self.lbl_status.setStyleSheet(f"color: {color}; font-weight: bold;")

    # ------------------------------------------------------------------ thread signals
    def _on_telegram(self, telegram):
        now = time.monotonic()
        if self._last_rx is not None:
            self._intervals.append(now - self._last_rx)
        self._last_rx = now
        self.last_telegram = telegram

        changed = False
        for ch in telegram.channels:
            key = f"SG{ch.index}"
            series = self.series.get(key)
            if series is None:
                self.series[key] = SgSeries(ch.index, ch.gas, len(self.window.times))
                changed = True
            elif series.species != ch.gas:
                series.species = ch.gas
                changed = True
        if changed:
            self.window._force_layout_rebuild()

        proto = telegram.protocol
        note = "" if proto == "SIG2" else "  - SIG1: no device status (select SIG2 on the analyzer for warm-up/error flags)"
        self.panel.set_info(f"{telegram.product} {telegram.version}, {len(telegram.channels)} channel(s), "
                            f"protocol {proto}{note}")

    def _on_link_state(self, state, detail):
        self._link_state = (state, detail)
        level = {'Connected': 'ok', 'Connecting': 'idle', 'Searching': 'idle',
                 'No data': 'error', 'Disconnected': 'error'}.get(state, 'idle')
        self.panel.set_link(f"{state} - {detail}" if detail else state, level)
        color = {'ok': 'green', 'error': 'red'}.get(level, 'orange')
        self._set_status_label(state, color)

    def _on_identified(self, port, identity):
        self.panel.identity = dict(identity)
        self.window.save_settings()

    # ------------------------------------------------------------------ status model
    def _interval(self):
        if len(self._intervals) >= 2:
            ordered = sorted(self._intervals)
            return ordered[len(ordered) // 2]
        return None

    def _stale(self, now):
        if self._last_rx is None:
            return False
        interval = self._interval()
        limit = max(5.0, 3.0 * interval) if interval else float(self.panel.spin_timeout.value())
        return (now - self._last_rx) > limit

    def current_status(self):
        """-> (status_text, level). Text is also what is written to the CSV (SG_status)."""
        if not self.active:
            return 'INACTIVE', 'idle'
        now = time.monotonic()
        if self._last_rx is None:
            if now - self._activated_at > self.panel.spin_timeout.value():
                return 'NO_DATA', 'error'
            return 'CONNECTING', 'idle'
        if self._stale(now):
            return 'NO_DATA', 'error'
        t = self.last_telegram
        code = t.status_code
        if code == 2:
            return 'ERROR', 'error'
        if code == 1:
            return 'WARMUP', 'warn'
        if code not in (None, 0):
            return f'STATUS_{code}', 'error'
        if all(not c.valid for c in t.channels):
            return 'NO_VALUES', 'warn'
        return ('NORMAL' if code == 0 else 'OK'), 'ok'

    def alarm(self):
        """-> None or (level, banner_text, wants_audio)."""
        status, level = self.current_status()
        if level not in ('warn', 'error'):
            return None
        audio = level == 'error' and self.panel.chk_audio.isChecked()
        detail = self._link_state[1]
        if status == 'ERROR':
            text = "\u26a0\ufe0f SMARTGAS ERROR: analyzer reports a fault (check its error/status codes)"
        elif status == 'WARMUP':
            text = "\u23f3 SMARTGAS WARM-UP: analyzer readings are not valid yet"
        elif status == 'NO_VALUES':
            text = "\u23f3 SMARTGAS: analyzer sends no valid readings (warm-up or fault?)"
        elif status == 'NO_DATA':
            text = "\u26a0\ufe0f SMARTGAS LINK LOST: no data from analyzer"
            if detail:
                text += f" ({detail})"
            text += " - reconnecting automatically"
        else:
            text = f"\u26a0\ufe0f SMARTGAS {status.replace('_', ' ')}"
        return level, text, audio

    # ------------------------------------------------------------------ plotting
    def _plot_enabled(self):
        return self.active and self.panel.chk_plot.isChecked()

    def plot_series(self):
        if not self._plot_enabled():
            return []
        return [s for _, s in sorted(self.series.items(), key=lambda kv: kv[1].channel)]

    def layout_key(self):
        return tuple((s.key, s.species) for s in self.plot_series())

    def history(self, key):
        series = self.series.get(key)
        return series.hist if series else deque()

    def tick(self, flash_on=None):
        """Once per plot tick: extend the histories (same length as ``window.times``) and refresh UI."""
        now = time.monotonic()
        t = self.last_telegram
        fresh = t is not None and not self._stale(now)
        by_channel = {c.index: c for c in t.channels} if t else {}
        for series in self.series.values():
            ch = by_channel.get(series.channel)
            series.hist.append(ch.ppm if (fresh and ch is not None) else np.nan)

        if not self.active:
            return
        status, level = self.current_status()
        if flash_on is not None:
            self._flash = flash_on
        self.card.set_status(status, level, flash_on=self._flash)
        lines = []
        if fresh:
            for c in t.channels:
                if not c.valid:
                    lines.append(f"{c.gas}: --")
                elif c.unit.strip().lower() == 'ppm' or math.isnan(c.ppm):
                    lines.append(f"{c.gas}: {c.raw_value:.2f} {c.unit}")
                else:
                    lines.append(f"{c.gas}: {c.raw_value:.4g} {c.unit} ({c.ppm:.0f} ppm)")
        self.card.set_channels(lines)
        self.card.set_detail(self._link_state[1])

    def refresh_badge(self, flash_on):
        """Called by the 500 ms alarm-flash timer so warm-up/error badges blink."""
        self._flash = flash_on
        if self.active:
            status, level = self.current_status()
            self.card.set_status(status, level, flash_on=flash_on)

    def clear_history(self):
        for series in self.series.values():
            series.hist.clear()

    # ------------------------------------------------------------------ logging
    def log_snapshot(self):
        status, _ = self.current_status()
        channels = {}
        if self.last_telegram is not None and not self._stale(time.monotonic()):
            for c in self.last_telegram.channels:
                channels[c.index] = {'gas': c.gas, 'ppm': c.ppm, 'raw': c.raw_value, 'unit': c.unit}
        return {'status': status, 'channels': channels}
