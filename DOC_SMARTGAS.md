# SmartGas ANAREX Analyzer (optional, RS232 serial)

Optional integration of the smartGAS **ANAREX V2.x** multi-gas analyzer. Nothing changes for users who do not
enable it: no extra UI on the dashboard, no extra plots, no extra CSV columns, no serial port is opened.

Reference: *ANAREX User Manual V2.0*, section 11.6 (serial communication protocol) and 5.6.1 (RS232 settings).

## 1. Analyzer setup

* Connect the DB-9 RS232 port through a USB-RS232 adapter (default **9600 baud, 8N1**).
* On the analyzer: *System set → COM set* → text output **ON** (the cycle time is settable, default 1 s).
* Choose protocol **SIG2** there if you want warm-up/error flags. **SIG1 is the analyzer default and carries no
  device status** – with SIG1 only *link lost* and *no valid readings* can be flagged.

## 2. Using it in the app

1. **Settings tab → SmartGas ANAREX Analyzer → "Use a SmartGas ANAREX analyzer"**. The group expands.
2. Leave *Port* on **Auto** (recommended) or pick a COM port; set baud rate / link-lost alarm time if needed.
3. **Main Dashboard → Activate SmartGas**. A *SmartGas ANAREX* card appears in the sidebar with the status badge and
   one line per channel (native unit, plus ppm for Vol.% channels).

Settings are saved in `settings.json` under `"smartgas"` (`enabled`, `port`, `baudrate`, `no_data_timeout_s`,
`plot`, `audio_enabled`, and the remembered USB adapter `identity`).

## 3. Connection robustness (why no more unplug/restart)

| Situation | Behaviour |
|---|---|
| USB adapter pulled / analyzer powered off | Read error or "port disappeared" → port closed, state *Disconnected*, retries forever with back-off (1 s → 5 s) |
| Adapter re-plugged, Windows gives another COM number | *Auto* mode scans ports (remembered VID:PID / serial number first), **listens** for a valid telegram and reconnects – no restart |
| Port opens but nothing arrives | State *No data* after the link-lost time, hint "check that COM set text output is ON"; port is re-opened after ≥30 s |
| Bytes arrive but are not telegrams | Same, with the hint "check baud rate / protocol" |
| Line noise, partial reads, joining mid-telegram | Byte-level framing resynchronises on `[` … `]\r\n`; bad frames are dropped |
| Other instruments' ports (ADAM, ECSense, Bluetooth) | Never probed – they are excluded, and probing only listens, it never writes |

## 4. Status / alarms

Status is derived from the SIG2 status field (0 normal, 1 warm-up, 2 error), the link state and data age:

| Status | Meaning | Shown as |
|---|---|---|
| `NORMAL` / `OK` | SIG2 normal / SIG1 with valid readings | green badge |
| `WARMUP` / `NO_VALUES` | analyzer warming up / all channel values invalid | amber badge + amber flashing banner (no beep) |
| `ERROR` | analyzer fault (SIG2 status 2, or any other non-zero code) | red badge + red flashing banner + beep* |
| `NO_DATA` | link lost (no telegram for max(5 s, 3 × cycle), or no first telegram within the link-lost time) | red badge + red flashing banner + beep* |

\* the beep follows the "Audio alarm on error / link lost" checkbox. The banner is shared with the pressure alarms.
While the data is stale the plot shows gaps (NaN) and the CSV shows NaN – old values are never re-logged as readings.

## 5. Plotting

Values are converted to **ppm** (`Vol.% × 10 000`, `ppb ÷ 1000`); units that cannot be converted (e.g. `mg/m3`) are
shown in the card but not plotted.

* **Separate Gas Plots**: one chart per gas *species*. The same gas from different sensors / the analyzer is overlaid
  (analyzer lines are dashed and labelled `SG CHn (GAS)`); a gas nobody else measures (e.g. CO2, SO2, NO) gets its own chart.
* **Combined Gas Plot**: unchanged – everything on one axis.

## 6. CSV logging

When the analyzer is enabled, these columns are appended (after the pressure columns), for 5 channels:

`SG_CH1_gas, SG_CH1_ppm, SG_CH1_raw, SG_CH1_unit, … SG_CH5_*, SG_status`

* `_gas` species reported by the analyzer, `_ppm` converted value, `_raw`/`_unit` exactly as sent.
* `SG_status`: `NORMAL`, `OK`, `WARMUP`, `NO_VALUES`, `ERROR`, `STATUS_n`, `NO_DATA`, `CONNECTING`, `INACTIVE`.
* Unused channels: empty gas/unit, `NaN` values.
* The header is fixed so it stays valid if the analyzer's channel configuration changes during a run.
* Appending to an existing CSV whose layout differs (with vs. without `SG_` columns) is refused with a message –
  choose a new file name. With the analyzer disabled the CSV format is exactly as before.

## 7. Code map

| File | Role |
|---|---|
| [smartgas_protocol.py](smartgas_protocol.py) | Pure-Python SIG1/SIG2 parser, stream framing, checksum, unit conversion (no Qt/serial) |
| [smartgas_thread.py](smartgas_thread.py) | `SmartGasThread`: port discovery, reconnect, watchdog |
| [smartgas_ui.py](smartgas_ui.py) | Settings panel + sidebar status card |
| [smartgas_integration.py](smartgas_integration.py) | `SmartGasController`: status/alarm model, plot series, log snapshot |
| `tests/test_smartgas.py`, `tests/test_smartgas_gui.py` | Parser/thread tests with a simulated analyzer (unplug, re-plug on another COM, silence, garbage) and offscreen GUI tests |

Run the tests with `python -m pytest tests -q` (no hardware needed).

## 8. Open points to confirm on the real analyzer

* **SIG2 checksum**: the manual says "XOR all the data before" without saying whether `[` is included. Both readings are
  accepted; once one verifies, only that one is enforced (and the link label says "checksum unverified" until then).
* **What the analyzer prints during warm-up** is not documented ("no measured value displayed"). Non-numeric value
  fields (`-----`) are accepted and treated as invalid; a warm-up with literal zeros would only be recognised with SIG2.
