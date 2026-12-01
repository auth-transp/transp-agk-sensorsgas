# ecSense Multi-Sensor Monitor

ecSense is a Python-based multi-threaded graphical application designed for real-time monitoring, visualization, and data logging of multiple gas sensors. Developed using PyQt6 and Matplotlib, it supports a hybrid hardware setup integrating both digital and analog sensor architectures.

---

## 🚀 Key Features

*   **Real-Time Dashboard & Visualization**:
    *   Dynamic Matplotlib canvas with two layout modes: **Combined Gas Plot** (sharing axis) or **Separate Gas Plots** (stacked vertical charts) for Gas Concentration, Temperature, and Humidity.
    *   **Popup Axis Controls & Rolling Time Window**: Independent per-sensor Y-axis limit customization (Sensor 1, 2, and 3 Gas Y Min/Max, Temp Y Min/Max, Humidity Y Min/Max) and rolling X-axis time window filtering (displaying last $N$ seconds). Automatically switches to Separate Gas Plots mode when independent gas Y-ranges are specified.
    *   Live-updating Sidebar display showing current values (ppm, °C, %RH) color-coded per sensor.
    *   Visual status labels indicating connection states (`Connected`, `Connecting`, `Disconnected`, `Error`).
*   **Dual Hardware Integration**:
    *   **ECSense (Digital)**: Direct interfacing with ECSense TB200B digital gas modules via UART (FTDI USB-to-serial).
    *   **Membrapor (Analog)**: Reading analog 4-20mA current outputs mapped to gas concentrations using Advantech **ADAM-4017+** or **ADAM-4019+** 8-channel ADC modules over RS-485 via **Advantech ASCII Protocol** (`adam_driver.py`) or **Modbus RTU Protocol** (`adam_driver_modbus.py`).
    *   **ADAM Model Selector**: GUI dropdown in Settings tab allowing user choice between ADAM-4017+ and ADAM-4019+ hardware.
*   **Hardware Resiliency & Concurrency**:
    *   **Singleton COM Port Sharing (`AdamManager`)**: A thread-safe management module allowing multiple analog sensors to share a single serial port/adapter without packet collision or "Access Denied" errors.
*   **FTDI Serial Number Binding**: Prevents misconfiguration due to Windows dynamically re-assigning COM ports. The software maps configuration definitions directly to the physical FTDI chip's unique serial number.
*   **Auto-Reconnect Loop**: Both `SensorThread` (ECSense digital) and `AdamThread` (Membrapor analog) run independent background reconnect loops. If a cable is unplugged, the thread retries automatically without crashing the GUI. `AdamThread` additionally triggers a reconnect after 5 consecutive failed reads.
*   **Auto-Discovery by Gas Type**: Scans available serial ports and queries basic metadata (`0xD1` command) to auto-bind to the correct sensor based on the desired gas type configuration.
*   **Visual LED Identification**: Remotely toggles the sensor's physical onboard running lights to identify modules in a multi-sensor array.
*   **ADAM-4019+ Fixed-Width Parser**: The ADAM-4019+ returns inactive channels as 7-space-padded fields (not signed numeric tokens). The ASCII driver uses fixed-width 7-char slices to parse all 8 channels correctly, with a regex fallback for older ADAM-4017+ compact responses.
*   **Configurable Data Logging & Deployment**:
    *   Saves data directly to CSV with high-resolution timestamps and relative "passed seconds" elapsed timers.
    *   Adjustable logging frequencies (1s, 5s, 10s, 30s) running on isolated timers to avoid GUI blockage.
    *   **Single-EXE PyInstaller Build System**: Supports standalone execution (`dist/GasSensorMonitor.exe`) with user data stored in `%LOCALAPPDATA%\GasSensorMonitor` via `runtime_user_data_fixed.py`.

---

## 🛠️ System Architecture & File Structure

```mermaid
graph TD
    Main[main.py / GasSensorMonitor.exe] --> Hook[runtime_user_data_fixed.py]
    Hook --> GUI[gui_app.py: MainWindow]
    GUI --> Thread1[sensor_thread.py: SensorThread 1]
    GUI --> Thread2[sensor_thread.py: SensorThread 2]
    GUI --> Thread3[sensor_thread.py: SensorThread 3]
    GUI --> Logger[data_logger.py: DataLogger]
    GUI --> AxisDialog[gui_app.py: AxisControlDialog]
    
    Thread1 -.-> |UART / ECSense| DigitalSensor[sensor_driver.py: TB200BSensor]
    Thread2 -.-> |UART / ECSense| DigitalSensor
    
    Thread3 -.-> |RS-485 / ASCII or Modbus| AdamManager[adam_driver.py / adam_driver_modbus.py]
    AdamManager --> AdamADC[ADAM-4017+ / ADAM-4019+ Module]
    
    GUI --> Settings[%LOCALAPPDATA%/GasSensorMonitor/settings.json]
```

### File Catalog
*   [main.py](file:///e:/github/transp-agk-sensorsgas/main.py): Application entry point; initializes `QApplication` and styles the GUI with the PyQt Fusion style.
*   [gui_app.py](file:///e:/github/transp-agk-sensorsgas/gui_app.py): Core graphical interface logic including tab layout, plot builders, axis range controls (`AxisControlDialog`), ADAM model selector (`ADAM-4017+` vs `ADAM-4019+`), event-driven signal handlers, and settings persistence.
*   [sensor_thread.py](file:///e:/github/transp-agk-sensorsgas/sensor_thread.py): Implements the `QThread` background loops that query serial sensors at 1Hz and emit updates to the main GUI.
*   [sensor_driver.py](file:///e:/github/transp-agk-sensorsgas/sensor_driver.py): High/Low-level command set implementation for ECSense serial UART sensors.
*   [packet_parser.py](file:///e:/github/transp-agk-sensorsgas/packet_parser.py): Decodes binary packet frames from the UART stream and validates checks using an 8-bit checksum algorithm.
*   [adam_driver.py](file:///e:/github/transp-agk-sensorsgas/adam_driver.py): ASCII protocol driver and singleton manager (`AdamManager`) for Advantech ADAM-4017+ and ADAM-4019+ ADC modules. Parses the ADAM-4019+ 7-char fixed-width channel format. Includes auto-reconnect loop in `AdamThread`.
*   [adam_driver_modbus.py](file:///e:/github/transp-agk-sensorsgas/adam_driver_modbus.py): Alternative Modbus RTU protocol driver (`AdamModuleModbus` / `AdamManagerModbus`) for ADAM-4017+ and ADAM-4019+ ADC modules.
*   [data_logger.py](file:///e:/github/transp-agk-sensorsgas/data_logger.py): Thread-safe file writer formatting and appending recorded readings to a CSV sheet (adds `SG_` columns when the optional SmartGas analyzer is enabled).
*   `smartgas_protocol.py` / `smartgas_thread.py` / `smartgas_ui.py` / `smartgas_integration.py`: Optional SmartGas ANAREX analyzer support — see [DOC_SMARTGAS.md](DOC_SMARTGAS.md).
*   `mfc_driver.py` / `mfc_ui.py` / `mfc_integration.py`: Optional dual Sensirion SFC5500 MFC support — see [DOC_MFC.md](DOC_MFC.md).
*   [runtime_user_data_fixed.py](file:///e:/github/transp-agk-sensorsgas/runtime_user_data_fixed.py): Runtime initialization hook managing per-user settings and log redirection (`GasSensorMonitor.log`) in standalone `.exe` builds.
*   [adam_debug.py](file:///e:/github/transp-agk-sensorsgas/adam_debug.py): Interactive ASCII protocol terminal debugger for ADAM-4017+/4019+ — scan ports, read channels, run calibrated live loop, send raw commands.
*   [adam_debug_modbus.py](file:///e:/github/transp-agk-sensorsgas/adam_debug_modbus.py): Interactive Modbus RTU terminal debugger for ADAM-4017+/4019+ — same interface as `adam_debug.py` but over Modbus, raw integer register values.
*   [debug_uart.py](file:///e:/github/transp-agk-sensorsgas/debug_uart.py): Non-interactive UART diagnostic script for ECSense TB200B sensors — sends all command variants and validates checksums.
*   [BUILD_FIXED_SINGLE_EXE.bat](file:///e:/github/transp-agk-sensorsgas/BUILD_FIXED_SINGLE_EXE.bat): PyInstaller build script. Uses `.venv` Python. Produces a **single-file** `dist\GasSensorMonitor.exe` (~55 MB).
*   [RESET_PACKAGED_SETTINGS.bat](file:///e:/github/transp-agk-sensorsgas/RESET_PACKAGED_SETTINGS.bat): Utility batch file to reset standalone executable settings to defaults.
*   `settings.json`: Configuration file that saves sensor bindings (COM ports, serials, brands, ADAM models, gas types, plots, ADAM channel mappings, calibrations, and axis limits).

---

## 📖 Deep-Dive Reference Documentation

To understand communication protocols, user interface operations, and hardware specifications in detail, please refer to the following local documents:

*   📘 **[Overall GUI Architecture & Settings Guide](DOC_OVERALL_GUI.md)**: Details the design of the Main Dashboard tab, Axis Controls dialog, Settings tab (ADAM model selection), data logging fields, and internal PyQt state management.
*   📘 **[ECSense Digital Sensors Guide](DOC_ECSENSE_DIGITAL.md)**: Explains active/passive operation modes, FTDI serial binding, auto-discovery mechanisms, and LED flash controls.
*   📘 **[Analog Sensors & ADAM-4017+ / ADAM-4019+ Integration](DOC_ANALOG_ADAM.md)**: Covers analog 4-20mA ADC parsing, ADAM-4017+ vs ADAM-4019+ hardware specs, ASCII vs Modbus protocols, the singleton `AdamManager` architecture, and calibration formulas.
*   📘 **[TB200B UART Communication Protocol Reference](UART.md)**: Full register, hex command, and byte-frame reference specs for command strings (mode switching, reading, query codes, and checksum logic).
*   📘 **[SmartGas ANAREX Analyzer (optional)](DOC_SMARTGAS.md)**: RS232 telegram protocol (SIG1/SIG2), auto-reconnecting serial link, warm-up/error alarm, per-gas plot grouping and the `SG_` CSV columns.
*   📘 **[Sensirion SFC5500 MFCs (optional)](DOC_MFC.md)**: Dual USB-SHDLC control, calibration & serial binding, timed flow programs, shared `Flow (slpm)` plot, deviation alarm, and `MFC` CSV columns.

---

## ⚙️ Installation & Setup

### Prerequisites
*   Python 3.8 or higher.
*   FTDI USB-to-serial drivers (usually pre-loaded on Windows, or downloadable from the FTDI chip website).
*   RS-485 serial interface drivers (for analog ADAM module support).

### Installation Steps
1.  Clone this repository or copy the directory structure into your workspace.
2.  Install all required Python libraries via pip:
    ```bash
    pip install -r requirements.txt
    ```

---

## 🚦 How to Run & Build

### Launching from Python Source
Execute the primary script to launch the GUI:
```bash
python main.py
```

### Building & Running Standalone Executable (.exe)
To package the app into a **single-file** Windows executable:

> **Prerequisite:** The project `.venv` must exist with dependencies installed (`pip install -r requirements.txt`). PyInstaller is installed automatically into the venv on first build.

1.  Run the build script:
    ```cmd
    BUILD_FIXED_SINGLE_EXE.bat
    ```
2.  The compiled executable will be output to **`dist\GasSensorMonitor.exe`** (single file, ~61 MB).
3.  Application logs and user configuration will be maintained under `%LOCALAPPDATA%\GasSensorMonitor\`.
4.  The bundled `settings.json` is copied to the user folder on first launch. Run `RESET_PACKAGED_SETTINGS.bat` to restore defaults.

> **Note:** PyInstaller may exit with code 1 due to harmless cross-platform import warnings (Linux/macOS modules like `grp`, `pwd`, `termios`). The build script ignores this exit code and checks for the EXE file directly.

#### Known Build / Runtime Issues

| Symptom | Root cause | Fix |
| :--- | :--- | :--- |
| `ModuleNotFoundError: No module named 'PIL'` on EXE launch | `matplotlib 3.10+` imports `PIL.Image` from `matplotlib.colors` at startup — it is no longer optional. | `PIL` must **not** be in `excludes`; `PIL`, `PIL.Image`, `PIL.BmpImagePlugin`, `PIL.PngImagePlugin` are listed as `hiddenimports` in the `.spec`. |
| `ModuleNotFoundError: No module named 'unittest'` on EXE launch | `pyparsing.testing` imports `unittest` at module load time, pulled in via `matplotlib._fontconfig_pattern` → `pyparsing` → `pyparsing.testing`. | `unittest` must **not** be in `excludes`. It has been removed; a guard comment in the `.spec` explains why. |
| Build exits code 1 even on success | PyInstaller writes cross-platform warnings (`grp`, `pwd`, `termios`) to stderr; some shells treat any stderr output as an error. | Normal — check that `dist\GasSensorMonitor.exe` exists. The `.bat` script does this already. |
| App starts but settings reset every run | The `.corrected_build_v2_defaults_installed` marker was deleted or the EXE was rebuilt without first deleting `%LOCALAPPDATA%\GasSensorMonitor\`. | Run `RESET_PACKAGED_SETTINGS.bat` then relaunch. |

### Running Diagnostics & Testing
Standalone command-line utilities for verifying hardware connections independently of the GUI:

*   **ADAM-4017+ / ADAM-4019+ (ASCII Protocol)** — interactive terminal:
    ```bash
    python adam_debug.py
    # then: open COM7 → config → read → loop 1
    ```
*   **ADAM-4017+ / ADAM-4019+ (Modbus RTU)** — interactive terminal:
    ```bash
    python adam_debug_modbus.py
    # then: open COM7 → read → loop 1
    ```
*   **ECSense TB200B UART** — non-interactive, tests all command variants:
    ```bash
    python debug_uart.py --port COM3
    ```
    See [DOC_ECSENSE_DIGITAL.md](DOC_ECSENSE_DIGITAL.md) Section 5 for details on what each test checks.
