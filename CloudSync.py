"""
# CloudSync.py
# Polls Google Apps Script periodically (outside StateModel, checked in stateDo),
# stages incoming schedules/refills, fires schedule_received / refill_received,
# sends dose logs/events, and queues failed requests for retry.
"""

import json
import time
from Counters import SoftwareTimer, Time
from Log import *
from HttpClient import HttpClient
import config


class CloudSync:
    """Talks to our Google Apps Script web page on a timer and saves missed messages if Wi-Fi drops.

    Regularly asks the server (GET) for new schedules or Refilled clicks, sends dose logs and
    alert events (POST), and stores failed sends in flash memory to try again later.
    """

    def __init__(
        self,
        deviceId=None,
        appsScriptUrl=None,
        apiToken=None,
        pollIntervalSeconds=None,
        net=None,
        schedule=None,
        pillMeter=None,
        model=None,
        httpClient=None,
    ):
        """Set up web server settings, links to schedule/meter/state machine, and a poll timer.

        Also loads the last known schedule version, refill count, and any unsent log queue
        from flash storage so nothing is lost across reboots.
        """
        self.deviceId = deviceId if deviceId is not None else config.DEVICE_ID
        self.appsScriptUrl = appsScriptUrl if appsScriptUrl is not None else config.APPS_SCRIPT_URL
        self.apiToken = apiToken if apiToken is not None else config.API_TOKEN
        self.pollIntervalSeconds = (
            pollIntervalSeconds if pollIntervalSeconds is not None else config.POLL_INTERVAL_SEC
        )
        self.net = net
        self.schedule = schedule
        self.pillMeter = pillMeter
        self.model = model
        self.httpClient = httpClient if httpClient is not None else HttpClient(config.HTTP_TIMEOUT_SEC)

        self.scheduleVersion = 0
        self.refillCount = 0
        self._refillInitialized = False
        self.pendingLogQueue = []
        self.timeSynced = False
        self._syncStatePath = "syncstate.json"
        self._queuePath = "logqueue.json"

        self.polltimer = SoftwareTimer("polltimer", self)
        self._loadSyncState()
        self._loadQueue()

    def _loadSyncState(self):
        """Read the last known schedule version and refill counter from syncstate.json.

        Called at startup so the Pico doesn't re-apply old updates on every reboot.
        """
        try:
            with open(self._syncStatePath, "r") as f:
                data = json.load(f)
            self.scheduleVersion = int(data.get("scheduleVersion", 0))
            self.refillCount = int(data.get("refillCount", 0))
            self._refillInitialized = bool(data.get("refillInitialized", False))
        except Exception:
            self.scheduleVersion = 0
            self.refillCount = 0
            self._refillInitialized = False

    def _saveSyncState(self):
        """Save the current schedule version and refill counter to syncstate.json.

        Called whenever Google Apps Script sends a newer schedule or refill number.
        """
        try:
            with open(self._syncStatePath, "w") as f:
                json.dump({
                    "scheduleVersion": self.scheduleVersion,
                    "refillCount": self.refillCount,
                    "refillInitialized": self._refillInitialized,
                }, f)
        except Exception as e:
            Log.e(f"CloudSync sync state save failed: {e}")

    def _loadQueue(self):
        """Load any dose logs or events that failed to send earlier from logqueue.json.

        Called at startup so offline events are retried once Wi-Fi connects.
        """
        try:
            with open(self._queuePath, "r") as f:
                self.pendingLogQueue = json.load(f)
        except Exception:
            self.pendingLogQueue = []

    def _saveQueue(self):
        """Save the latest 30 unsent messages to logqueue.json so flash memory never fills up.

        Called whenever an upload fails offline or queued messages finish sending.
        """
        try:
            # Cap queue length so flash/RAM never fills up during extended outages
            self.pendingLogQueue = self.pendingLogQueue[-30:]
            with open(self._queuePath, "w") as f:
                json.dump(self.pendingLogQueue, f)
        except Exception as e:
            Log.e(f"CloudSync queue save failed: {e}")

    def _formatTimeTuple(self, tm):
        """Turn a Pico time tuple into a standard "YYYY-MM-DD HH:MM:SS" text timestamp.

        Used when formatting scheduledTime and actualTime for Google Sheets.
        Returns the formatted timestamp string, or "" if tm is None.
        """
        if tm is None:
            return ""
        try:
            return f"{tm[0]:04d}-{tm[1]:02d}-{tm[2]:02d} {tm[3]:02d}:{tm[4]:02d}:{tm[5]:02d}"
        except Exception:
            return str(tm)

    def setTimeSynced(self, synced):
        """Tell CloudSync the clock is synced and start the first web poll in 1 second.

        Called once in State 0 right after Wi-Fi connects and NTP sets the clock.
        """
        wasSynced = self.timeSynced
        self.timeSynced = bool(synced)
        if self.timeSynced and not wasSynced:
            # Trigger a quick first poll (1s) right after startup sync
            self.polltimer.start(1)

    def checkPoll(self):
        """Let the poll timer check whether it is time to contact Google Apps Script.

        Called on every loop tick inside stateDo() across States 1 through 10.
        """
        self.polltimer.check()

    def checkPollIfTimeSynced(self):
        """Check the poll timer during State 0 only after the clock has synced.

        Prevents polling before Wi-Fi is connected and timestamps are valid.
        """
        if self.timeSynced:
            self.checkPoll()

    def timeout(self, name):
        """Run one sync cycle when polltimer finishes, then restart the timer.

        If Wi-Fi is connected, pulls updates and retries queued messages; if Wi-Fi is
        down, logs a warning, skips cleanly, and tries again on the next interval.
        """
        if name != "polltimer":
            return
        try:
            if self.net and self.net.isConnected():
                self._pollAppsScript()
                self.flushQueue()
            else:
                Log.w("CloudSync poll skipped: Wi-Fi not connected")
        finally:
            self.polltimer.start(self.pollIntervalSeconds)

    def _pollAppsScript(self):
        """Ask Google Apps Script (GET) if a new schedule or caregiver Refilled click arrived.

        If the server doesn't reply or sends an error, logs a warning and keeps the old
        schedule; otherwise fires schedule_received or refill_received on StateModel.
        """
        if "YOUR_DEPLOYMENT_ID" in self.appsScriptUrl or "YOUR_SECRET_API_TOKEN" in self.apiToken:
            Log.w("CloudSync poll skipped: configure APPS_SCRIPT_URL and API_TOKEN in config.py")
            return
        url = (
            f"{self.appsScriptUrl}?action=poll"
            f"&token={self.apiToken}&deviceId={self.deviceId}"
        )
        data = self.httpClient.get(url)
        if not isinstance(data, dict) or data.get("error"):
            Log.w(f"CloudSync poll failed ({self.appsScriptUrl}): {data}")
            return
        if "slots" not in data:
            Log.w(f"CloudSync poll missing 'slots' (check Deployment A URL/token): {data}")
            return

        # 1. Check for schedule updates (or bootstrap if local schedule is empty)
        newVersion = int(data.get("version", self.scheduleVersion))
        slots = data.get("slots", [])
        needsBootstrap = (
            self.schedule is not None
            and not self.schedule.hasActiveSchedule()
            and self.schedule.pendingPayload is None
            and len(slots) > 0
        )
        Log.i(f"CloudSync poll OK: server v{newVersion} (local v{self.scheduleVersion}), {len(slots)} slot(s)")
        if newVersion > self.scheduleVersion or needsBootstrap:
            self.scheduleVersion = newVersion
            self._saveSyncState()
            if self.schedule is not None:
                self.schedule.stagePending({
                    "slots": slots,
                    "refillDate": data.get("refillDate", "")
                })
            if self.model is not None:
                self.model.processEvent("schedule_received")

        # 2. Check for caregiver Refilled button press
        newRefillCount = int(data.get("refillCount", self.refillCount))
        if not self._refillInitialized:
            self.refillCount = newRefillCount
            self._refillInitialized = True
            self._saveSyncState()
        elif newRefillCount > self.refillCount:
            self.refillCount = newRefillCount
            self._saveSyncState()
            if self.pillMeter is not None:
                self.pillMeter.stagePendingRefill()
            if self.model is not None:
                self.model.processEvent("refill_received")

    def _postOrQueue(self, payload):
        """Send a message to Google Apps Script (POST), or save it to flash if Wi-Fi is down.

        Ensures dose logs and alerts are never lost during temporary Wi-Fi dropouts.
        Returns True if the server confirmed receipt, or False if saved for retry.
        """
        if self.net and self.net.isConnected():
            res = self.httpClient.post(self.appsScriptUrl, payload)
            if isinstance(res, dict) and not res.get("error"):
                return True
        Log.w("CloudSync POST failed/offline; queuing payload for retry")
        self.pendingLogQueue.append(payload)
        self._saveQueue()
        return False

    def sendDoseLog(self, medNames, scheduledTime, actualTime, status, minsLate):
        """Send a taken, confirmation-missed, or missed dose record to the Google Sheet.

        Called in Result states (5, 6, 7) and State 9; queues to flash automatically if Wi-Fi
        is down or the server fails to respond.
        """
        payload = {
            "token": self.apiToken,
            "deviceId": self.deviceId,
            "action": "dose_log",
            "medNames": medNames,
            "scheduledTime": self._formatTimeTuple(scheduledTime),
            "actualTime": self._formatTimeTuple(actualTime),
            "status": status,
            "minsLate": int(minsLate)
        }
        self._postOrQueue(payload)

    def sendEvent(self, eventType, medNames, scheduledTime, actualTime):
        """Send an immediate alert, wrong-time warning, low-refill, or empty event to Apps Script.

        Triggers caregiver alert emails on the server and queues to flash if offline.
        """
        payload = {
            "token": self.apiToken,
            "deviceId": self.deviceId,
            "action": "event",
            "eventType": eventType,
            "medNames": medNames,
            "scheduledTime": self._formatTimeTuple(scheduledTime),
            "actualTime": self._formatTimeTuple(actualTime)
        }
        self._postOrQueue(payload)

    def sendRefillAlertIfNeeded(self, pillMeter):
        """Send a "refill_needed" alert to email the caregiver when only 1 dose remains.

        Called right after consuming a dose in State 5 or State 6.
        """
        if pillMeter is None:
            return
        if pillMeter.remainingDoses == 1:
            self.sendEvent("refill_needed", "", None, Time.getTime())

    def flushQueue(self):
        """Send up to 3 saved offline messages while Wi-Fi is connected.

        Called after each poll so old logs catch up without freezing the device loop; stops
        on the first failure and keeps unsent items on flash.
        """
        if not self.pendingLogQueue or not (self.net and self.net.isConnected()):
            return
        remaining = []
        sentCount = 0
        for idx, item in enumerate(self.pendingLogQueue):
            # Send up to 3 queued items per poll cycle to avoid blocking the loop
            if sentCount >= 3:
                remaining.extend(self.pendingLogQueue[idx:])
                break
            res = self.httpClient.post(self.appsScriptUrl, item)
            if isinstance(res, dict) and not res.get("error"):
                sentCount += 1
            else:
                remaining.extend(self.pendingLogQueue[idx:])
                break
        if len(remaining) != len(self.pendingLogQueue):
            self.pendingLogQueue = remaining
            self._saveQueue()
