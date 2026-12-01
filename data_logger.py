import csv
import os
import math
from datetime import datetime

# SmartGas (ANAREX) analyzer columns, only present when the optional analyzer is enabled.
SG_PREFIX = "SG_"
SG_MAX_CHANNELS = 5


def sg_headers():
    headers = []
    for ch in range(1, SG_MAX_CHANNELS + 1):
        headers.extend([
            f"SG_CH{ch}_gas",     # species name as reported by the analyzer (e.g. CO2)
            f"SG_CH{ch}_ppm",     # value converted to ppm (Vol.% x 10000); NaN if invalid/unconvertible
            f"SG_CH{ch}_raw",     # value exactly as sent by the analyzer
            f"SG_CH{ch}_unit",    # unit as sent by the analyzer
        ])
    headers.append("SG_status")   # NORMAL / WARMUP / ERROR / OK (SIG1) / NO_VALUES / NO_DATA (link lost)
    return headers


class DataLogger:
    def __init__(self, filename="sensor_data.csv"):
        self.filename = None
        self.start_time = None
        self.sg_enabled = False
        self.headers = self._build_headers()
        if filename:
            self.set_filename(filename)

    def _build_headers(self):
        headers = ["timestamp", "passed_secs"]
        for i in range(1, 4):
            headers.extend([
                f"S{i}_gas_ppb",
                f"S{i}_gas_ug_m3",
                f"S{i}_temperature_c",
                f"S{i}_humidity_rh"
            ])
        for p in range(1, 3):
            headers.extend([
                f"P{p}_pressure_mbar",
                f"P{p}_voltage_v"
            ])
        if self.sg_enabled:
            headers.extend(sg_headers())
        return headers

    def set_sg_enabled(self, enabled):
        """Add (or remove) the SG_ columns. Call before set_filename()."""
        self.sg_enabled = bool(enabled)
        self.headers = self._build_headers()

    def set_filename(self, filename):
        self.filename = filename
        self._initialize_file()

    def start_session(self):
        """Records the start time of the logging session."""
        self.start_time = datetime.now()

    def _initialize_file(self):
        """Creates the file with headers if it doesn't exist."""
        if not self.filename:
            return
        if not os.path.exists(self.filename) or os.path.getsize(self.filename) == 0:
            with open(self.filename, 'w', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=self.headers)
                writer.writeheader()
            return

        # Appending to an existing file: rows would be misaligned if the SmartGas columns differ.
        with open(self.filename, 'r', newline='') as f:
            existing = next(csv.reader(f), [])
        has_sg = any(name.startswith(SG_PREFIX) for name in existing)
        if (self.sg_enabled or has_sg) and existing != self.headers:
            raise ValueError(
                "The existing CSV file has a different column layout "
                f"({'with' if has_sg else 'without'} SmartGas SG_ columns) than the current settings "
                f"({'with' if self.sg_enabled else 'without'}). Choose a new file name."
            )

    def log(self, s1_data, s2_data, s3_data, p1_data=None, p2_data=None, sg_data=None):
        """
        Appends a new reading to the CSV file.
        sX_data should be a dict with keys: 'gas_ppb', 'gas_ug_m3', 'temperature_c', 'humidity_rh'
        pX_data should be a dict with keys: 'pressure_mbar', 'voltage_v'
        sg_data (only used when SmartGas logging is enabled) is a dict:
            {'status': str, 'channels': {1: {'gas', 'ppm', 'raw', 'unit'}, ...}}
        If a sensor is disconnected or errored, its data should be None, and NaN will be written.
        """
        now = datetime.now()
        passed_secs = (now - self.start_time).total_seconds() if self.start_time else 0.0
        row = {
            'timestamp': now.isoformat(),
            'passed_secs': f"{passed_secs:.1f}"
        }

        sensor_data_list = [s1_data, s2_data, s3_data]

        for i, data in enumerate(sensor_data_list, start=1):
            if data is None:
                row[f"S{i}_gas_ppb"] = "NaN"
                row[f"S{i}_gas_ug_m3"] = "NaN"
                row[f"S{i}_temperature_c"] = "NaN"
                row[f"S{i}_humidity_rh"] = "NaN"
            else:
                row[f"S{i}_gas_ppb"] = data.get('gas_ppb', "NaN")
                row[f"S{i}_gas_ug_m3"] = data.get('gas_ug_m3', "NaN")
                row[f"S{i}_temperature_c"] = data.get('temperature_c', "NaN")
                row[f"S{i}_humidity_rh"] = data.get('humidity_rh', "NaN")

        pressure_data_list = [p1_data, p2_data]
        for p, data in enumerate(pressure_data_list, start=1):
            if data is None:
                row[f"P{p}_pressure_mbar"] = "NaN"
                row[f"P{p}_voltage_v"] = "NaN"
            else:
                row[f"P{p}_pressure_mbar"] = data.get('pressure_mbar', "NaN")
                row[f"P{p}_voltage_v"] = data.get('voltage_v', "NaN")

        if self.sg_enabled:
            sg_data = sg_data or {}
            channels = sg_data.get('channels') or {}
            for ch in range(1, SG_MAX_CHANNELS + 1):
                entry = channels.get(ch)
                row[f"SG_CH{ch}_gas"] = entry['gas'] if entry else ""
                row[f"SG_CH{ch}_ppm"] = self._num(entry['ppm']) if entry else "NaN"
                row[f"SG_CH{ch}_raw"] = self._num(entry['raw']) if entry else "NaN"
                row[f"SG_CH{ch}_unit"] = entry['unit'] if entry else ""
            row["SG_status"] = sg_data.get('status', "NO_DATA")

        try:
            with open(self.filename, 'a', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=self.headers, extrasaction='ignore')
                writer.writerow(row)
        except Exception as e:
            print(f"Error logging data: {e}")

    @staticmethod
    def _num(value):
        try:
            if value is None or math.isnan(value):
                return "NaN"
        except TypeError:
            return "NaN"
        return f"{value:.4f}"
