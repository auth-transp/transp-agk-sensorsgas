# Sensirion SFC5500 Mass Flow Controllers (optional, 2x USB SHDLC)

Optional integration of two Sensirion **SFC5500-0.5slpm** mass flow controllers via `sensirion-shdlc-sfc5xxx`
(over two separate USB-SHDLC connections). When disabled, no MFC dashboard controls, Flow plots, or CSV
columns are shown, and no MFC COM ports are probed.

## 1. Settings (`MFC Settings` tab)

* **Enable Sensirion SFC5500 MFCs**: opt-in master toggle.
* **Plot Flow History**: shows/hides the shared `Flow (slpm)` bottom-row chart.
* **Flow Deviation Alarm / Audio Alarm**: flags an amber banner warning if `Run` is ON for ≥5 s and measured
  flow differs from the setpoint by more than `max(0.02, 10% fullscale)` slpm.
* **Per-MFC (`MFC 1`, `MFC 2`)**:
  * **Port / Device SN**: `Auto` discovers each controller via `get_serial_number()` and binds its device SN
    so `MFC1` and `MFC2` never swap if Windows reassigns COM numbers; manual COM override is also available.
  * **Baudrate**: defaults to `115200` (SHDLC slave address `0`).
  * **Gas Calibration**: reads valid stored calibrations from the `SFC5500` (`Read Calibrations`) and lets you
    activate any gas table (`activate_calibration()`). Flow always uses `slpm` (`USER_DEFINED` medium unit).
  * **Timed Flow Program**: editable step table (`Duration (min)` | `Flow (slpm)`). Programs step sequentially
    and **always return flow to `0.000 slpm`** and stop `Run` when finished or stopped.

## 2. Main Dashboard & Safety

* **Activate MFC1 / MFC2**: opens the connection, sets `set_setpoint_persist(False)`, forces `0.000 slpm` with
  the valve closed (`FORCE_CLOSED`), and monitors flow.
* **Set + Run / Program**: flow only starts when `Run` or `Program` is toggled ON. Turning `Run` OFF,
  deactivating, closing the window, or hitting an unhandled exception commands `0.000 slpm` and closes the valve.
* **Sidebar & Plot**: live `Flow (slpm)` readout in the sidebar and a shared `Flow (slpm)` subplot alongside
  Temperature, Humidity, and Pressure (with `Flow (slpm)` limits in `Axis Controls...`).

## 3. CSV Logging

When MFCs are enabled, these columns are appended:

`MFC1_gas, MFC1_setpoint_slpm, MFC1_flow_slpm, MFC2_gas, MFC2_setpoint_slpm, MFC2_flow_slpm`

If an MFC is not running (idle, stopped, or disconnected), both `setpoint_slpm` and `flow_slpm` are logged as `0.0000`.
