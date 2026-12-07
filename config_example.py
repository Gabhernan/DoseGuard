"""
# config_example.py
# Template configuration, GPIO pin mapping, placeholder secrets, and DEMO_MODE settings
# for DoseGuard (Smart Medication Dose Tracker) on Raspberry Pi Pico W.
# Copy this file to config.py locally and fill in your credentials before uploading.
"""

# ==================== HARDWARE PINS ====================
LCD_SDA_PIN = 0
LCD_SCL_PIN = 1

LIGHT_STRIP_PIN = 13
LIGHT_STRIP_NUM_LEDS = 8

BUZZER_PIN = 14
CONFIRM_BTN_PIN = 15

GREEN_LED_PIN = 16
YELLOW_LED_PIN = 17
RED_LED_PIN = 18

LDR1_PIN = 26  # Compartment 1 (ADC0)
LDR2_PIN = 27  # Compartment 2 (ADC1)
LDR3_PIN = 28  # Compartment 3 (ADC2)

# ==================== LDR CALIBRATION ====================
# Set LDR_LOW_ACTIVE = True when 10k resistor goes to 3.3V and LDR goes to AGND
# (brighter light -> lower ADC value -> tripped below threshold).
LDR_LOW_ACTIVE = True
LDR1_THRESHOLD = 30000
LDR2_THRESHOLD = 30000
LDR3_THRESHOLD = 30000

# ==================== WI-FI & TIMEZONE ====================
WIFI_SSID = "YOUR_WIFI_SSID"
WIFI_PASSWORD = "YOUR_WIFI_PASSWORD"
NTP_STD_OFFSET = -5  # US Eastern Standard Time (Net.updateTime handles US DST)

# ==================== CLOUD & RELIABILITY ====================
APPS_SCRIPT_URL = "https://script.google.com/macros/s/YOUR_DEPLOYMENT_ID/exec"
API_TOKEN = "YOUR_SECRET_API_TOKEN"
HEALTHCHECKS_URL = "https://hc-ping.com/YOUR_CHECK_UUID"
DEVICE_ID = "pico-tracker-01"
HTTP_TIMEOUT_SEC = 4  # Keep well below the ~8.3s RP2040 hardware watchdog limit

# ==================== MODE & WATCHDOG ====================
DEMO_MODE = True         # True = shortened timers (seconds) and 3-dose capacity
ENABLE_WATCHDOG = False  # Set False for initial testing; set True for final demo
WATCHDOG_TIMEOUT_MS = 8000

# ==================== SUPPLY METER ====================
CAPACITY_DOSES = 3  # Full refill = 3 doses (3=green, 2=yellow, 1=flash red, 0=empty)

# ==================== TIMER DURATIONS ====================
if DEMO_MODE:
    # Shortened timers (seconds) for fast live demonstrations
    TIME_SCALE_PER_MIN = 1       # 1 schedule grace minute = 1 second in demo
    WIFI_RETRY_SEC = 5
    DISPLAY_REFRESH_SEC = 5
    LID_CHIRP_SEC = 10
    REMINDER_INTERVAL_SEC = 5    # 3 reminders x 5s = 15s before Alert
    CONFIRM_TIMEOUT_SEC = 15
    FEEDBACK_SEC = 5
    WARNING_SOUND_SEC = 10
    EMPTY_TONE_SEC = 4
    EMPTY_ALARM_REPEAT_SEC = 30
    EARLY_WINDOW_SEC = 15
    POLL_INTERVAL_SEC = 5
    HEARTBEAT_INTERVAL_SEC = 20
else:
    # Production timers (seconds)
    TIME_SCALE_PER_MIN = 60
    WIFI_RETRY_SEC = 10
    DISPLAY_REFRESH_SEC = 60
    LID_CHIRP_SEC = 120          # 2 minutes
    REMINDER_INTERVAL_SEC = 300  # 5 minutes (3 reminders = 15 minutes)
    CONFIRM_TIMEOUT_SEC = 180    # 3 minutes
    FEEDBACK_SEC = 5
    WARNING_SOUND_SEC = 30
    EMPTY_TONE_SEC = 10
    EMPTY_ALARM_REPEAT_SEC = 3600  # 1 hour
    EARLY_WINDOW_SEC = 300       # 5 minutes
    POLL_INTERVAL_SEC = 30
    HEARTBEAT_INTERVAL_SEC = 900 # 15 minutes
