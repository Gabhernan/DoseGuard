/**
 * Code.gs
 * Google Apps Script backend for the Smart Medication Dose Tracker.
 *
 * Responsibilities:
 *  1. doGet(e):
 *     - When action=poll (from Pico W): validates API_TOKEN and returns schedule + refillCount JSON.
 *     - Otherwise (from browser): serves the Caregiver Web Page (Index.html).
 *  2. doPost(e):
 *     - Validates API_TOKEN and records dose_log / event payloads from Pico W into "Dose Log".
 *     - Sends caregiver alert emails (alert, missed, confirmation_missed, wrong_time_opening,
 *       refill_needed, empty).
 *  3. Caregiver UI server handlers (called via google.script.run from Index.html):
 *     - getDashboardData(), saveSchedule(formPayload), markRefilled(editorName).
 *  4. Time-driven summary emails:
 *     - sendDailySummaryEmail(), sendWeeklySummaryEmail(), installSummaryTriggers().
 */

// ==================== CONFIGURATION (EDIT BEFORE DEPLOYING) ====================
const DEFAULT_API_TOKEN = "YOUR_SECRET_API_TOKEN"; // Must match config.py API_TOKEN
const DEFAULT_CAREGIVER_EMAILS = "";               // Optional fallback e.g. "caregiver@gmail.com"; blank = Script owner
const TAB_SCHEDULE = "Schedule";
const TAB_DOSE_LOG = "Dose Log";
const TAB_AUDIT_LOG = "Audit Log";

// ==================== INITIALIZATION HELPERS ====================

/**
 * Set up the Google Sheet tabs and default settings on first install.
 * Run once from the Apps Script editor; safe to re-run without erasing data.
 */
function setupSheets() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const props = PropertiesService.getScriptProperties();

  if (!props.getProperty("API_TOKEN")) {
    props.setProperty("API_TOKEN", DEFAULT_API_TOKEN);
  }
  if (!props.getProperty("SCHEDULE_VERSION")) {
    props.setProperty("SCHEDULE_VERSION", "0");
  }
  if (!props.getProperty("REFILL_COUNT")) {
    props.setProperty("REFILL_COUNT", "0");
  }
  if (!props.getProperty("REFILL_DATE")) {
    props.setProperty("REFILL_DATE", "");
  }
  if (!props.getProperty("CAREGIVER_EMAILS")) {
    const owner = Session.getEffectiveUser().getEmail() || DEFAULT_CAREGIVER_EMAILS;
    props.setProperty("CAREGIVER_EMAILS", owner);
  }

  _ensureTab(ss, TAB_SCHEDULE, [
    "SlotID",
    "DoseTime",
    "Box (1-3)",
    "Medications",
    "GraceMinutes",
    "RefillDate",
    "UpdatedBy",
    "UpdatedAt"
  ]);

  _ensureTab(ss, TAB_DOSE_LOG, [
    "LoggedAt",
    "DeviceID",
    "RecordType",
    "Medications",
    "ScheduledTime",
    "ActualTime",
    "Status / EventType",
    "MinutesLate"
  ]);

  _ensureTab(ss, TAB_AUDIT_LOG, [
    "Timestamp",
    "Who (User)",
    "Action",
    "Details"
  ]);

  Logger.log("Setup complete! Tabs verified: Schedule, Dose Log, Audit Log.");
}

/**
 * Find a tab by name, or create it with a styled frozen header row if missing.
 * Used before reading or writing Schedule, Dose Log, and Audit Log.
 * Returns the Google Sheet tab object.
 */
function _ensureTab(ss, name, headers) {
  let sheet = ss.getSheetByName(name);
  if (!sheet) {
    sheet = ss.insertSheet(name);
  }
  if (sheet.getLastRow() === 0) {
    sheet.appendRow(headers);
    const headerRange = sheet.getRange(1, 1, 1, headers.length);
    headerRange.setFontWeight("bold");
    headerRange.setBackground("#1a73e8");
    headerRange.setFontColor("#ffffff");
    sheet.setFrozenRows(1);
    sheet.autoResizeColumns(1, headers.length);
  }
  return sheet;
}

/**
 * Get the secret API token that the Pico W must send with every poll or log.
 * Reads ScriptProperties first, falling back to DEFAULT_API_TOKEN.
 * Returns the secret token string.
 */
function _getApiToken() {
  const propToken = PropertiesService.getScriptProperties().getProperty("API_TOKEN");
  return propToken || DEFAULT_API_TOKEN;
}

/**
 * Get the comma-separated email addresses where caregiver alerts should be sent.
 * Checks saved settings first, then falls back to the script owner's Gmail.
 * Returns the recipient email string (or "" if unavailable).
 */
function _getCaregiverEmails() {
  const stored = PropertiesService.getScriptProperties().getProperty("CAREGIVER_EMAILS");
  if (stored && stored.trim()) return stored.trim();
  if (DEFAULT_CAREGIVER_EMAILS && DEFAULT_CAREGIVER_EMAILS.trim()) return DEFAULT_CAREGIVER_EMAILS.trim();
  return Session.getEffectiveUser().getEmail() || "";
}

/**
 * Identify who is logged in on the Caregiver Web Portal for the Audit Log.
 * Falls back to the script owner label if Google hides non-owner emails.
 * Returns a readable user email or label string.
 */
function _getCurrentUserLabel() {
  // Active user email is populated automatically when Caregiver deployment requires Google login.
  // Consumer @gmail deployments may blank active user for non-owners, falling back gracefully.
  const active = Session.getActiveUser().getEmail();
  if (active) return active;
  const effective = Session.getEffectiveUser().getEmail();
  return effective ? effective + " (owner session)" : "Caregiver (Google Auth)";
}

/**
 * Package a JavaScript object as a JSON text reply for the Pico W.
 * Returns an Apps Script ContentService TextOutput response.
 */
function _jsonResponse(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

/**
 * Format right now as "yyyy-MM-dd HH:mm:ss" in the script's local timezone.
 * Returns the formatted timestamp string.
 */
function _nowIsoLocal() {
  const tz = Session.getScriptTimeZone() || "America/New_York";
  return Utilities.formatDate(new Date(), tz, "yyyy-MM-dd HH:mm:ss");
}

/**
 * Add a "who changed what" row to the Audit Log tab with a timestamp.
 * Called whenever a caregiver saves edits, clicks Refilled, or a bad token is sent.
 */
function _appendAudit(who, action, details) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = _ensureTab(ss, TAB_AUDIT_LOG, ["Timestamp", "Who (User)", "Action", "Details"]);
  sheet.appendRow([_nowIsoLocal(), who, action, details]);
}

// ==================== PICO W HTTP ENDPOINTS ====================

/**
 * Handle incoming GET requests from both the Pico W and caregiver browsers.
 * Replies with schedule JSON when action=poll and the token matches, or serves Index.html.
 * Returns a JSON TextOutput for the Pico or an HtmlOutput page for a browser.
 */
function doGet(e) {
  const params = (e && e.parameter) ? e.parameter : {};

  // 1. Pico W poll endpoint
  if (params.action === "poll") {
    if (params.token !== _getApiToken()) {
      _appendAudit("Pico (" + (params.deviceId || "unknown") + ")", "Unauthorized Poll", "Invalid token");
      return _jsonResponse({ error: "Unauthorized" });
    }
    const payload = _buildSchedulePollPayload();
    return _jsonResponse(payload);
  }

  // 2. Serve Caregiver HTML dashboard
  setupSheets();
  const tpl = HtmlService.createTemplateFromFile("Index");
  return tpl
    .evaluate()
    .setTitle("Smart Medication Dose Tracker — Caregiver Portal")
    .setXFrameOptionsMode(HtmlService.XFrameOptionsMode.ALLOWALL);
}

/**
 * Receive dose_log and event POST uploads from the Pico W after checking the API token.
 * Appends a row to Dose Log and triggers immediate caregiver alert emails if needed.
 * Returns a JSON reply confirming the saved record or describing any error.
 */
function doPost(e) {
  try {
    if (!e || !e.postData || !e.postData.contents) {
      return _jsonResponse({ error: "Empty POST body" });
    }

    const body = JSON.parse(e.postData.contents);
    if (body.token !== _getApiToken()) {
      _appendAudit("Pico (" + (body.deviceId || "unknown") + ")", "Unauthorized POST", "Invalid token");
      return _jsonResponse({ error: "Unauthorized" });
    }

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const logSheet = _ensureTab(ss, TAB_DOSE_LOG, [
      "LoggedAt",
      "DeviceID",
      "RecordType",
      "Medications",
      "ScheduledTime",
      "ActualTime",
      "Status / EventType",
      "MinutesLate"
    ]);

    const nowStr = _nowIsoLocal();
    const deviceId = body.deviceId || "pico-tracker";
    const action = body.action || "";

    if (action === "dose_log") {
      const meds = body.medNames || "";
      const schedTime = body.scheduledTime || "";
      const actualTime = body.actualTime || "";
      const status = body.status || "";
      const minsLate = Number(body.minsLate || 0);

      logSheet.appendRow([nowStr, deviceId, "dose_log", meds, schedTime, actualTime, status, minsLate]);
      _sendEmailForDoseStatus(status, meds, schedTime, actualTime, minsLate, deviceId);
      return _jsonResponse({ ok: true, recorded: "dose_log", status: status });
    }

    if (action === "event") {
      const eventType = body.eventType || "";
      const meds = body.medNames || "";
      const schedTime = body.scheduledTime || "";
      const actualTime = body.actualTime || "";

      logSheet.appendRow([nowStr, deviceId, "event", meds, schedTime, actualTime, eventType, 0]);
      _sendEmailForEventType(eventType, meds, schedTime, actualTime, deviceId);
      return _jsonResponse({ ok: true, recorded: "event", eventType: eventType });
    }

    return _jsonResponse({ error: "Unknown action: " + action });
  } catch (err) {
    return _jsonResponse({ error: String(err) });
  }
}

/**
 * Build the JSON schedule and refill payload sent to the Pico W during polls.
 * Reads active dose rows from the Schedule tab plus version and refill counters.
 * Returns a dictionary with version, refillCount, refillDate, and slots.
 */
function _buildSchedulePollPayload() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const props = PropertiesService.getScriptProperties();
  const sheet = _ensureTab(ss, TAB_SCHEDULE, [
    "SlotID", "DoseTime", "Box (1-3)", "Medications", "GraceMinutes", "RefillDate", "UpdatedBy", "UpdatedAt"
  ]);

  const rows = sheet.getDataRange().getValues();
  const slots = [];
  for (let i = 1; i < rows.length; i++) {
    const row = rows[i];
    const timeVal = row[1];
    const boxVal = Number(row[2]);
    const medsVal = String(row[3] || "").trim();
    const graceVal = Number(row[4] || 30);

    const timeStr = _formatSheetTime(timeVal);
    if (!timeStr) continue;

    slots.push({
      time: timeStr,
      box: (boxVal >= 1 && boxVal <= 3) ? boxVal : 1,
      meds: medsVal || "Medication",
      graceMinutes: graceVal > 0 ? graceVal : 30
    });
  }

  return {
    version: Number(props.getProperty("SCHEDULE_VERSION") || 0),
    refillCount: Number(props.getProperty("REFILL_COUNT") || 0),
    refillDate: props.getProperty("REFILL_DATE") || "",
    slots: slots
  };
}

/**
 * Turn a Google Sheet Date cell or time text into standard "HH:mm:ss" 24-hour text.
 * Returns the formatted time string, or "" if the cell is blank or invalid.
 */
function _formatSheetTime(val) {
  if (!val && val !== 0) return "";
  if (Object.prototype.toString.call(val) === "[object Date]") {
    const tz = Session.getScriptTimeZone() || "America/New_York";
    return Utilities.formatDate(val, tz, "HH:mm:ss");
  }
  const s = String(val).trim();
  if (/^\d{1,2}:\d{2}(:\d{2})?$/.test(s)) {
    const parts = s.split(":");
    const hh = parts[0].padStart(2, "0");
    const mm = parts[1].padStart(2, "0");
    const ss = (parts[2] || "00").padStart(2, "0");
    return hh + ":" + mm + ":" + ss;
  }
  return "";
}

// ==================== CAREGIVER WEB UI HANDLERS ====================

/**
 * Collect the current schedule, 24-hour/7-day summary counts, and latest 15 logs.
 * Called by Index.html on page load and during background refreshes.
 * Returns the complete dashboard data object for the Caregiver Portal UI.
 */
function getDashboardData() {
  setupSheets();
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const props = PropertiesService.getScriptProperties();
  const payload = _buildSchedulePollPayload();

  // Compute summary stats from Dose Log (last 24h + last 7d) and fetch latest rows
  const logSheet = ss.getSheetByName(TAB_DOSE_LOG);
  const logRows = logSheet ? logSheet.getDataRange().getValues() : [];
  const nowMs = Date.now();
  const oneDayMs = 24 * 60 * 60 * 1000;
  const sevenDaysMs = 7 * oneDayMs;

  const summaryToday = _emptyCounts();
  const summaryWeek = _emptyCounts();
  const recentLogs = [];

  const tz = Session.getScriptTimeZone() || "America/New_York";
  for (let i = logRows.length - 1; i >= 1; i--) {
    const r = logRows[i];
    const parsedDate = _parseSheetDate(r[0]);
    const loggedAtStr = _formatCellTime(r[0], tz);
    const ageMs = isNaN(parsedDate.getTime()) ? sevenDaysMs + 1 : (nowMs - parsedDate.getTime());
    const recType = String(r[2]);
    const statusOrEvent = String(r[6]);

    if (ageMs <= oneDayMs) _tallyRecord(summaryToday, recType, statusOrEvent);
    if (ageMs <= sevenDaysMs) _tallyRecord(summaryWeek, recType, statusOrEvent);

    if (recentLogs.length < 15) {
      recentLogs.push({
        loggedAt: loggedAtStr,
        deviceId: String(r[1]),
        type: recType,
        meds: String(r[3]),
        scheduledTime: _formatCellTime(r[4], tz),
        actualTime: _formatCellTime(r[5], tz),
        status: statusOrEvent,
        minsLate: Number(r[7] || 0)
      });
    }
  }

  // Recent Audit Log rows
  const auditSheet = ss.getSheetByName(TAB_AUDIT_LOG);
  const auditRows = auditSheet ? auditSheet.getDataRange().getValues() : [];
  const recentAudit = [];
  for (let i = auditRows.length - 1; i >= 1 && recentAudit.length < 15; i--) {
    recentAudit.push({
      timestamp: _formatCellTime(auditRows[i][0], tz),
      who: String(auditRows[i][1]),
      action: String(auditRows[i][2]),
      details: String(auditRows[i][3])
    });
  }

  return {
    userEmail: _getCurrentUserLabel(),
    caregiverEmails: _getCaregiverEmails(),
    version: payload.version,
    refillCount: payload.refillCount,
    refillDate: payload.refillDate,
    slots: payload.slots,
    summaryToday: summaryToday,
    summaryWeek: summaryWeek,
    recentLogs: recentLogs,
    recentAudit: recentAudit,
    sheetUrl: ss.getUrl(),
    lastRefreshed: _nowIsoLocal()
  };
}

/**
 * Save updated schedule slots, refill date, and caregiver emails from the web form.
 * Increases SCHEDULE_VERSION so the Pico pulls the change on its next poll and writes an Audit Log row.
 * Returns the refreshed dashboard data object.
 */
function saveSchedule(formPayload) {
  setupSheets();
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const props = PropertiesService.getScriptProperties();
  const sheet = ss.getSheetByName(TAB_SCHEDULE);

  const slots = (formPayload && Array.isArray(formPayload.slots)) ? formPayload.slots : [];
  const refillDate = (formPayload && formPayload.refillDate) ? String(formPayload.refillDate).trim() : "";
  const caregiverEmails = (formPayload && formPayload.caregiverEmails !== undefined)
    ? String(formPayload.caregiverEmails).trim()
    : _getCaregiverEmails();
  const userLabel = (formPayload && formPayload.editorName && formPayload.editorName.trim())
    ? formPayload.editorName.trim() + " (" + _getCurrentUserLabel() + ")"
    : _getCurrentUserLabel();

  // Clear existing data rows (keep header row 1)
  const lastRow = sheet.getLastRow();
  if (lastRow > 1) {
    sheet.getRange(2, 1, lastRow - 1, 8).clearContent();
  }

  const nowStr = _nowIsoLocal();
  const validRows = [];
  for (let i = 0; i < slots.length; i++) {
    const s = slots[i];
    const formattedTime = _formatSheetTime(s.time);
    if (!formattedTime) continue;
    const box = Math.min(3, Math.max(1, Number(s.box || 1)));
    const meds = String(s.meds || "").trim() || "Medication";
    const grace = Math.max(1, Number(s.graceMinutes || 30));
    validRows.push([i + 1, formattedTime, box, meds, grace, refillDate, userLabel, nowStr]);
  }

  if (validRows.length > 0) {
    sheet.getRange(2, 1, validRows.length, 8).setValues(validRows);
  }

  const nextVersion = Number(props.getProperty("SCHEDULE_VERSION") || 0) + 1;
  props.setProperty("SCHEDULE_VERSION", String(nextVersion));
  props.setProperty("REFILL_DATE", refillDate);
  if (caregiverEmails) {
    props.setProperty("CAREGIVER_EMAILS", caregiverEmails);
  }

  const summaryDesc = validRows.length + " slot(s), refillDate=" + (refillDate || "none") + ", version=" + nextVersion;
  _appendAudit(userLabel, "Updated Schedule", summaryDesc);

  return getDashboardData();
}

/**
 * Record a caregiver click on the "Mark Refilled" button from Index.html.
 * Increases REFILL_COUNT so the Pico resets PillMeter to full on its next poll and logs both tabs.
 * Returns the refreshed dashboard data object.
 */
function markRefilled(editorName) {
  setupSheets();
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const props = PropertiesService.getScriptProperties();

  const nextRefill = Number(props.getProperty("REFILL_COUNT") || 0) + 1;
  props.setProperty("REFILL_COUNT", String(nextRefill));

  const userLabel = (editorName && String(editorName).trim())
    ? String(editorName).trim() + " (" + _getCurrentUserLabel() + ")"
    : _getCurrentUserLabel();

  const logSheet = ss.getSheetByName(TAB_DOSE_LOG);
  logSheet.appendRow([_nowIsoLocal(), "web-portal", "refill", "Full capacity reset", "", _nowIsoLocal(), "refilled", 0]);
  _appendAudit(userLabel, "Clicked Refilled", "refillCount incremented to " + nextRefill);

  return getDashboardData();
}

// ==================== CAREGIVER EMAIL ALERTS ====================

/**
 * Email caregivers immediately when a dose ends as missed or confirmation_missed.
 * Called from doPost() right after saving a dose_log row.
 */
function _sendEmailForDoseStatus(status, meds, schedTime, actualTime, minsLate, deviceId) {
  const to = _getCaregiverEmails();
  if (!to) return;

  if (status === "missed" || status === "missed - no doses loaded") {
    MailApp.sendEmail({
      to: to,
      subject: "[Medication Tracker] MISSED DOSE Alert (" + deviceId + ")",
      body:
        "A scheduled medication dose was MISSED.\n\n" +
        "Status: " + status + "\n" +
        "Medications: " + meds + "\n" +
        "Scheduled Time: " + schedTime + "\n" +
        "Logged At: " + actualTime + "\n" +
        "Device: " + deviceId
    });
  } else if (status === "confirmation_missed") {
    MailApp.sendEmail({
      to: to,
      subject: "[Medication Tracker] Confirmation Missed (" + deviceId + ")",
      body:
        "The correct compartment was opened, but the patient did NOT press the Confirm button before the confirmation timer expired.\n\n" +
        "Medications: " + meds + "\n" +
        "Scheduled Time: " + schedTime + "\n" +
        "Logged At: " + actualTime + "\n" +
        "Device: " + deviceId
    });
  }
}

/**
 * Email caregivers immediately on alert, wrong_time_opening, refill_needed, or empty events.
 * Called from doPost() right after saving an event row.
 */
function _sendEmailForEventType(eventType, meds, schedTime, actualTime, deviceId) {
  const to = _getCaregiverEmails();
  if (!to) return;

  const subjectsAndBodies = {
    alert: {
      subject: "[Medication Tracker] URGENT: Dose Escalated to Alert (" + deviceId + ")",
      body:
        "The patient has not opened the due compartment after 3 reminder cycles.\n" +
        "The device is now in ALERT mode (flashing red LED + escalating alarm).\n\n" +
        "Medications: " + meds + "\n" +
        "Scheduled Time: " + schedTime + "\n" +
        "Time: " + actualTime
    },
    wrong_time_opening: {
      subject: "[Medication Tracker] WARNING: Wrong-Time Box Opening (" + deviceId + ")",
      body:
        "A compartment lid was opened outside its scheduled dose window.\n" +
        "The device displayed 'DO NOT TAKE DOSE' and sounded a warning.\n\n" +
        "Time: " + actualTime + "\n" +
        "Device: " + deviceId
    },
    refill_needed: {
      subject: "[Medication Tracker] Refill Needed Soon (1 Dose Remaining)",
      body:
        "The Smart Medication Dose Tracker has only 1 scheduled dose remaining.\n" +
        "Please prepare a refill and click 'Refilled' on the caregiver web portal once loaded.\n\n" +
        "Next Scheduled Refill Date: " + (PropertiesService.getScriptProperties().getProperty("REFILL_DATE") || "Not set") + "\n" +
        "Time: " + actualTime
    },
    empty: {
      subject: "[Medication Tracker] CRITICAL: No Doses Loaded (Empty)",
      body:
        "The Smart Medication Dose Tracker has 0 doses remaining and entered NoDosesLoaded.\n" +
        "No doses can be dispensed until you refill the compartments and click 'Refilled' on the web page.\n\n" +
        "Time: " + actualTime + "\n" +
        "Device: " + deviceId
    }
  };

  const template = subjectsAndBodies[eventType];
  if (template) {
    MailApp.sendEmail({
      to: to,
      subject: template.subject,
      body: template.body
    });
  }
}

// ==================== DAILY & WEEKLY SUMMARY TRIGGERS ====================

/**
 * Create a zeroed counter object for tallying dose outcomes and warning events.
 * Returns a fresh dictionary with onTime, late, missed, confirmMissed, wrongTime, and alerts set to 0.
 */
function _emptyCounts() {
  return { onTime: 0, late: 0, missed: 0, confirmMissed: 0, wrongTime: 0, alerts: 0 };
}

/**
 * Add one Dose Log row into the matching adherence or event summary counter.
 * Used by both getDashboardData() and daily/weekly email summaries.
 */
function _tallyRecord(counts, recType, statusOrEvent) {
  if (recType === "dose_log") {
    if (statusOrEvent === "on_time") counts.onTime++;
    else if (statusOrEvent === "late") counts.late++;
    else if (statusOrEvent === "confirmation_missed") counts.confirmMissed++;
    else if (statusOrEvent.indexOf("missed") === 0) counts.missed++;
  } else if (recType === "event") {
    if (statusOrEvent === "wrong_time_opening") counts.wrongTime++;
    else if (statusOrEvent === "alert") counts.alerts++;
  }
}

/**
 * Total up dose adherence over the past daysBack days and email a summary report.
 * Used by sendDailySummaryEmail() and sendWeeklySummaryEmail().
 */
function _sendPeriodSummary(daysBack, label) {
  const to = _getCaregiverEmails();
  if (!to) return;

  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const logSheet = ss.getSheetByName(TAB_DOSE_LOG);
  const rows = logSheet ? logSheet.getDataRange().getValues() : [];
  const cutoffMs = Date.now() - daysBack * 24 * 60 * 60 * 1000;
  const counts = _emptyCounts();

  for (let i = 1; i < rows.length; i++) {
    const dt = _parseSheetDate(rows[i][0]);
    if (!isNaN(dt.getTime()) && dt.getTime() >= cutoffMs) {
      _tallyRecord(counts, String(rows[i][2]), String(rows[i][6]));
    }
  }

  const totalDoses = counts.onTime + counts.late + counts.missed + counts.confirmMissed;
  const taken = counts.onTime + counts.late;
  const adherence = totalDoses > 0 ? Math.round((taken / totalDoses) * 100) + "%" : "N/A";
  const refillDate = PropertiesService.getScriptProperties().getProperty("REFILL_DATE") || "Not set";

  MailApp.sendEmail({
    to: to,
    subject: "[Medication Tracker] " + label + " Adherence Summary",
    body:
      label + " Medication Adherence Summary (" + _nowIsoLocal() + ")\n" +
      "--------------------------------------------------\n" +
      "Adherence Rate (Taken On-Time + Late): " + adherence + "\n" +
      "  - On Time:             " + counts.onTime + "\n" +
      "  - Late:                " + counts.late + "\n" +
      "  - Confirmation Missed: " + counts.confirmMissed + "\n" +
      "  - Missed:              " + counts.missed + "\n" +
      "  - Alert Escalations:   " + counts.alerts + "\n" +
      "  - Wrong-Time Openings: " + counts.wrongTime + "\n\n" +
      "Target Refill Date: " + refillDate + "\n" +
      "Google Sheet: " + ss.getUrl()
  });
}

/**
 * Send the automated 24-hour medication adherence summary email to caregivers.
 * Triggered daily at 8 PM after installSummaryTriggers() has been run.
 */
function sendDailySummaryEmail() {
  _sendPeriodSummary(1, "Daily (24h)");
}

/**
 * Send the automated 7-day medication adherence summary email to caregivers.
 * Triggered every Sunday at 8 PM after installSummaryTriggers() has been run.
 */
function sendWeeklySummaryEmail() {
  _sendPeriodSummary(7, "Weekly (7-Day)");
}

/**
 * Install the automated Daily (8 PM) and Weekly (Sunday 8 PM) email triggers.
 * Replaces any older summary triggers first; run once from the Apps Script editor.
 */
function installSummaryTriggers() {
  const existing = ScriptApp.getProjectTriggers();
  for (let i = 0; i < existing.length; i++) {
    const fn = existing[i].getHandlerFunction();
    if (fn === "sendDailySummaryEmail" || fn === "sendWeeklySummaryEmail") {
      ScriptApp.deleteTrigger(existing[i]);
    }
  }

  ScriptApp.newTrigger("sendDailySummaryEmail")
    .timeBased()
    .everyDays(1)
    .atHour(20)
    .create();

  ScriptApp.newTrigger("sendWeeklySummaryEmail")
    .timeBased()
    .onWeekDay(ScriptApp.WeekDay.SUNDAY)
    .atHour(20)
    .create();

  Logger.log("Installed daily (8 PM) and weekly (Sunday 8 PM) email triggers.");
}

// ==================== DATE PARSING & RESET HELPERS ====================

/**
 * Turn either a Google Sheets Date cell or a timestamp text string into a Date object.
 * Returns a JavaScript Date object so 24-hour and 7-day comparisons work reliably.
 */
function _parseSheetDate(val) {
  if (Object.prototype.toString.call(val) === "[object Date]") {
    return val;
  }
  return new Date(String(val).replace(" ", "T"));
}

/**
 * Format a Google Sheets Date cell or string cleanly as "yyyy-MM-dd HH:mm:ss".
 * Returns a readable timestamp string (or "" if empty) for the web portal tables.
 */
function _formatCellTime(val, tz) {
  if (!val && val !== 0) return "";
  if (Object.prototype.toString.call(val) === "[object Date]") {
    return Utilities.formatDate(val, tz, "yyyy-MM-dd HH:mm:ss");
  }
  return String(val);
}

/**
 * Clear Schedule, Dose Log, and Audit Log rows and reset version/refill counters to 0.
 * Keeps column headers, API_TOKEN, and CAREGIVER_EMAILS intact for a clean restart.
 */
function clearAllDataForReset() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  [TAB_SCHEDULE, TAB_DOSE_LOG, TAB_AUDIT_LOG].forEach(name => {
    const sh = ss.getSheetByName(name);
    if (sh && sh.getLastRow() > 1) {
      sh.deleteRows(2, sh.getLastRow() - 1);
    }
  });
  const props = PropertiesService.getScriptProperties();
  props.setProperty("SCHEDULE_VERSION", "0");
  props.setProperty("REFILL_COUNT", "0");
  props.setProperty("REFILL_DATE", "");
  Logger.log("Cleared Schedule, Dose Log, Audit Log, and reset version/refill counters.");
}
