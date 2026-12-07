# Google Sheet & Apps Script Web Server — Step-by-Step Setup Guide

Follow every step below in order to stand up the Google Sheet backend, the Caregiver Web Page (Google-authenticated), and the Pico W JSON API (`doGet` / `doPost`).

---

## Step 1: Create the Google Sheet & Open Apps Script
1. Go to [Google Sheets](https://sheets.google.com) and create a **Blank spreadsheet**. Name it `Medication Tracker Database`.
2. In the top menu click **Extensions → Apps Script**.
3. In the Apps Script editor:
   - Rename the project at the top left to `Medication Tracker Web App`.
   - Open the default `Code.gs` file, delete its starter contents, and paste the **entire** contents of `appsscript/Code.gs`.
   - Click the **+** next to **Files** → choose **HTML** → name it `Index` (Apps Script saves it as `Index.html` automatically — exact capitalization matters).
   - Delete the starter HTML in `Index.html` and paste the **entire** contents of `appsscript/Index.html`.
4. Click **Save** (`Ctrl+S` / `Cmd+S`).

---

## Step 2: Set Your Secret `API_TOKEN` & Initialize the Sheet Tabs
1. Pick a strong secret token (letters/numbers/underscores, no spaces or `#`, `&`, `?` characters — e.g. `medtracker_secret_2026_9x7k`).
2. In `Code.gs` line 20, replace `YOUR_SECRET_API_TOKEN` in `DEFAULT_API_TOKEN` with your secret token (and optionally fill `DEFAULT_CAREGIVER_EMAILS`). Save (`Cmd+S`).
3. In the toolbar dropdown next to **Debug**, select **`setupSheets`** and click **Run**.
4. Google will ask you to **Review Permissions**:
   - Choose your Google account → click **Advanced → Go to Medication Tracker Web App (unsafe)** → **Allow**.
5. Switch back to your Google Sheet tab and confirm that 3 formatted tabs now exist:
   - **`Schedule`**: `SlotID | DoseTime | Box (1-3) | Medications | GraceMinutes | RefillDate | UpdatedBy | UpdatedAt`
   - **`Dose Log`**: `LoggedAt | DeviceID | RecordType | Medications | ScheduledTime | ActualTime | Status / EventType | MinutesLate`
   - **`Audit Log`**: `Timestamp | Who (User) | Action | Details`

> *(Note: Because `setupSheets` stores `API_TOKEN` in `ScriptProperties`, if you ever change `DEFAULT_API_TOKEN` later after `setupSheets()` has already run, also update **`API_TOKEN`** under **Project Settings (gear icon) → Script Properties**.)*

---

## Step 3: Deploy the Web App (Two Deployments From One Script)

**Why two deployments?**
Google handles caregiver login automatically, **but** the Raspberry Pi Pico W (`HttpClient`) cannot click through a Google Login screen. Creating two deployments pointing to the **exact same `Code.gs` + Google Sheet** solves both securely:

### Deployment A — For the Pico W (uses `API_TOKEN`)
1. Top right: click **Deploy → New deployment**.
2. Click the gear icon next to *Select type* → **Web app**.
3. Set:
   - **Description**: `Pico API`
   - **Execute as**: `Me (your email)`
   - **Who has access**: **`Anyone`**
4. Click **Deploy**, authorize if prompted, and **copy the Web app URL** (`https://script.google.com/macros/s/.../exec`).
5. Copy `firmware/config_example.py` to `firmware/config.py` (which is gitignored so your credentials stay local) and paste that URL and token into `firmware/config.py`:
   - `APPS_SCRIPT_URL = "https://script.google.com/macros/s/YOUR_DEPLOYMENT_ID/exec"`
   - `API_TOKEN = "your_matching_secret_token"`

### Deployment B — For the Caregiver Web Page (Google Login Gated)
1. Top right: click **Deploy → New deployment**.
2. Choose **Web app** again and set:
   - **Description**: `Caregiver Portal`
   - **Execute as**: `Me (your email)`
   - **Who has access**: **`Anyone with a Google account`** (or **`Only myself`** if only one caregiver logs in).
3. Click **Deploy** and **bookmark this Web app URL** for the caregiver!
   - When opening Deployment B in a browser, Google enforces Google Sign-In before `Index.html` even loads.

> *(Important: Whenever you edit `Code.gs` or `Index.html` later, you must redeploy each active deployment for changes to go live: **Deploy → Manage deployments → Edit (pencil icon) → Version: New version → Deploy**.)*

---

## Step 4: Turn On Daily & Weekly Summary Email Triggers
1. In the Apps Script editor, select **`installSummaryTriggers`** from the function dropdown and click **Run**.
   - This creates:
     - Daily summary email every day between **8:00 PM – 9:00 PM** (`sendDailySummaryEmail`)
     - Weekly summary email every **Sunday 8:00 PM – 9:00 PM** (`sendWeeklySummaryEmail`)
2. Verify under the **Triggers (alarm clock icon)** tab on the left sidebar that both time-driven triggers appear.

---

## Step 5: Test the Web Server & Pico End-to-End Before Running `main.py`

### A. Test Caregiver Web Portal in Browser
1. Open **Deployment B** URL in your browser (sign into Google if prompted).
2. Add a test dose slot (for **2 minutes from now**, e.g. select Box `1`, Medications `Aspirin 81mg`, Grace `10`), enter your name + email, and click **Save Schedule & Sync Pico**.
3. Check the Google Sheet:
   - **`Schedule`** tab now shows row 2 with your dose slot.
   - **`Audit Log`** tab shows *Updated Schedule* with who made the change.

### B. Test Apps Script GET & POST From Your Browser & From the Pico
1. **Browser GET poll test**: open a tab to:
   `YOUR_DEPLOYMENT_A_URL?action=poll&token=YOUR_SECRET_API_TOKEN&deviceId=pico-tracker-01`
   - Expected JSON response: `{"version":1,"refillCount":0,"refillDate":"...","slots":[...]}`.
   - Change `token=wrong` to verify it returns `{"error":"Unauthorized"}`.
2. **Pico W `HttpClient.py` hardware test** (tests MicroPython `302` redirect following + `HTTP_TIMEOUT_SEC = 4`):
   - Make sure `firmware/config.py` has your `WIFI_SSID`, `WIFI_PASSWORD`, `APPS_SCRIPT_URL` (Deployment A), and `API_TOKEN`.
   - Upload `firmware/*.py` to `/` and `firmware/lib/*.py` to `/lib/` on the Pico W via Thonny, then run **`HttpClient.py`** directly:
     - Watch Thonny Shell print `GET result:` with your schedule JSON and `POST result: {'ok': True, ...}`.
   - Check the Google Sheet **`Dose Log`** tab to confirm the `test_ping` (`TestMed`) entry appeared!

### C. Resetting Google Sheet Data Before a Clean Demo (Optional)
- In the Apps Script editor, select **`clearAllDataForReset`** from the function dropdown and click **Run** to clear `Schedule`, `Dose Log`, `Audit Log`, and reset `SCHEDULE_VERSION` / `REFILL_COUNT` back to `0` while keeping your `API_TOKEN` and `CAREGIVER_EMAILS`.
