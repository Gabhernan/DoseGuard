# DoseGuard — Smart Medication Dose Tracker

Raspberry Pi Pico W (MicroPython) firmware, hardware state machine, and Google Apps Script web dashboard for a 3-compartment **DoseGuard** smart medication adherence tracker.

---

## System Diagrams

### UML Class Diagram
![DoseGuard UML Class Diagram](docs/diagrams/doseguardclass.svg)

### State Diagram (`States 0–10`)
![DoseGuard State Diagram](docs/diagrams/doseguardstate.svg)

### Sequence Diagram
![DoseGuard Sequence Diagram](docs/diagrams/sequence_diagram.png)

---

## Project Architecture & Attribution

### Our Team's Design & Code
These files implement the **DoseGuard** hardware controller, domain logic, cloud integration, and Caregiver Web Portal, built on top of `PicoLibrary`:

### PicoLibrary (from our professor)
- These files were **NOT written by our team**. They come from **PicoLibrary**, a MicroPython library created by our professor and published in a separate GitHub repository.
- Original source: **[PicoLibrary repository link](https://github.com/jitsengupta/PicoLibrary)**
- We included **12 PicoLibrary files our project uses**:
  - `StateModel.py`
  - `Counters.py`
  - `Sensors.py`
  - `Button.py`
  - `Lights.py`
  - `LightStrip.py`
  - `Buzzer.py`
  - `Displays.py`
  - `pico_i2c_lcd.py`
  - `lcd_api.py`
  - `Net.py`
  - `Log.py`

### AI-Assisted Code
- Parts of **our DoseGuard project code** (not `PicoLibrary`) were generated with the help of **Google Antigravity AI**.
- Files/classes that were mainly AI-assisted:
  - `main.py`
  - `MedicationController.py`
  - `MedicationSchedule.py`
  - `PillMeter.py`
  - `CloudSync.py`
  - `HeartbeatMonitor.py`
  - `HttpClient.py`
  - `FastAnalogSensor.py`
  - `appsscript/Code.gs`, `appsscript/Index.html`, and the setup/testing guides in `docs/`

---

## Hardware Pinout (`config_example.py`)

| Peripheral | GPIO Pin | Notes |
| :--- | :--- | :--- |
| I2C LCD (`SDA` / `SCL`) | `GP0` / `GP1` | 16x2 character LCD |
| NeoPixel `LightStrip` | `GP13` | `numleds = 8` |
| `PassiveBuzzer` | `GP14` | PWM audio tones |
| Confirm `Button` | `GP15` | `lowActive = True` (internal pull-up) |
| Green / Yellow / Red LEDs | `GP16` / `GP17` / `GP18` | Status indicators |
| Box 1 / 2 / 3 LDRs | `GP26` / `GP27` / `GP28` | ADC0, ADC1, ADC2 (`LDR_LOW_ACTIVE = True`) |

---

## Documentation Guides

- **[docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md)** — Complete step-by-step Google Sheet, Google Apps Script (`Code.gs` & `Index.html`), dual-deployment (`Pico API` + `Caregiver Portal`), and end-to-end test setup.
- **[docs/DEMO_AND_TEST_GUIDE.md](docs/DEMO_AND_TEST_GUIDE.md)** — LDR calibration + Healthchecks.io setup.
