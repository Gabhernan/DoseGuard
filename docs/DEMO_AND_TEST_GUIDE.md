# Testing Checklist, LDR Calibration, Healthchecks.io

Complete verification and demonstration guide for **DoseGuard** (`DEMO_MODE = True` recommended for testing, then enable `ENABLE_WATCHDOG = True` last).

---

## 1. Pre-Demo Hardware Calibration & External Setup

### A. How to Calibrate the 3 LDR Thresholds (`FastAnalogSensor.py`)
Each compartment (`GP26`, `GP27`, `GP28`) sees different ambient light depending on box geometry and room lighting. Run **`FastAnalogSensor.py`** directly in Thonny with `/*.py`:

1. Check wiring polarity in `/config.py`:
   - Voltage divider with `10kΩ` resistor to `3.3V` and LDR to `AGND` -> brighter light gives **lower** ADC reading -> keep `LDR_LOW_ACTIVE = True`.
   - If brighter light gives a **higher** ADC reading -> set `LDR_LOW_ACTIVE = False`.
   - **Floating pin tip:** If testing without all 3 physical LDRs connected and `LDR_LOW_ACTIVE = True`, jumper any unwired ADC pin (`GP26`, `GP27`, or `GP28`) directly to `3.3V` so a floating pin cannot drift low and cause phantom box-open triggers.
2. Open `FastAnalogSensor.py` on the Pico in Thonny and click **Run** (`__main__` prints `C1:<raw>(<tripped>) | C2:... | C3:...` every `0.3s`).
3. Measure each box closed vs. open (lid lifted in typical demo-room lighting):
   - **Closed reading** (example with `LDR_LOW_ACTIVE = True`): ~`45,000–60,000`
   - **Open reading**: ~`8,000–25,000`
4. Set each threshold halfway between its Closed and Open averages in `/config.py`:
   ```python
   LDR1_THRESHOLD = int((closed1 + open1) / 2)
   LDR2_THRESHOLD = int((closed2 + open2) / 2)
   LDR3_THRESHOLD = int((closed3 + open3) / 2)
   ```
   *(Example: if Box 1 reads `52000` closed and `16000` open, set `LDR1_THRESHOLD = 34000`.)*
5. Re-run `FastAnalogSensor.py` and verify opening/closing each lid flips `False` ↔ `True` cleanly within ~`0.3s` without flicker.

### B. How to Set Up Healthchecks.io (`/HeartbeatMonitor.py`)
1. Go to [healthchecks.io](https://healthchecks.io), sign in / create a free account, and click **Add Check**.
2. Name it `DoseGuard Smart Medication Tracker`.
3. Configure Period & Grace:
   - **During Demo (`DEMO_MODE = True`)**: Period = `1 minute`, Grace Time = `1 minute` (`HEARTBEAT_INTERVAL_SEC = 20`).
   - **Production (`DEMO_MODE = False`)**: Period = `15 minutes`, Grace Time = `5 minutes` (`HEARTBEAT_INTERVAL_SEC = 900`).
4. Copy the generated Ping URL (`https://hc-ping.com/<YOUR-UUID>`) into `HEALTHCHECKS_URL` in `/config.py`.
5. Run **`HeartbeatMonitor.py`** directly in Thonny: verify it prints `HeartbeatMonitor: Healthchecks.io ping OK` twice in 12 seconds and your Healthchecks.io dashboard turns green (`Up`).

### C. Flash Cleanup Helper Before Clean Runs (Optional)
During repeated testing, delete saved JSON state files on the Pico via Thonny (`View → Files` on Pico):
`schedule.json`, `pillmeter.json`, `syncstate.json`, `logqueue.json` if you want a completely fresh "first boot" State `0` run.
