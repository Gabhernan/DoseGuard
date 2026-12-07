"""
# MedicationSchedule.py
# Manages dose slots (time, box 1..3, medications, grace window), flash persistence,
# pending schedule staging, dose latching, early window checks, and countdown formatting.
"""

import json
import time
from Log import *
import config


class MedicationSchedule:
    """Stores the caregiver's daily pill schedule and figures out when the next dose is due.

    Saves schedule slots on flash memory so power loss doesn't erase them, tracks doses
    already finished today, and calculates countdown and grace-window seconds.
    """

    def __init__(self):
        """Create an empty schedule waiting to be loaded from flash or the web portal.

        Called once on startup by MedicationController.
        """
        self.slots = []
        self.refillDate = ""
        self.pendingPayload = None
        self.latchedSlot = None
        self.latchedDoseTime = None
        self.handledDoseKeys = set()
        self.flashPath = "schedule.json"

    def _nowTuple(self):
        """Get the Pico's current local clock time (already synced via Wi-Fi).

        Used internally before comparing scheduled dose times against right now.
        Returns an 8-item local time tuple.
        """
        return time.localtime()

    def _nowEpoch(self):
        """Get the current clock time as a single number of seconds for easy subtraction.

        Used internally for countdown and grace calculations.
        Returns integer seconds since the system clock epoch.
        """
        return time.mktime(self._nowTuple())

    def _parseTimeStr(self, timeStr):
        """Convert a text time like "08:30" or "08:30:00" into numeric hours, minutes, and seconds.

        Called when matching schedule slots sent from Google Apps Script.
        Returns (hour, minute, second) integers and raises ValueError if the text isn't a time.
        """
        parts = timeStr.strip().split(":")
        hour = int(parts[0])
        minute = int(parts[1])
        sec = int(parts[2]) if len(parts) >= 3 else 0
        return (hour, minute, sec)

    def _formatTime12h(self, hour, minute):
        """Turn 24-hour clock numbers into an easy-to-read AM/PM time for the LCD screen.

        Used to display the next dose time in WaitNextDose and WrongTimeOpening.
        Returns a string like "8:30 AM" or "3:40 PM".
        """
        suffix = "AM" if hour < 12 else "PM"
        h12 = hour % 12
        if h12 == 0:
            h12 = 12
        return f"{h12}:{minute:02d} {suffix}"

    def _doseKey(self, doseTuple, boxId):
        """Create a unique label for one day's dose in a specific box.

        Prevents a dose taken early from ringing again when its scheduled minute arrives.
        Returns a text ID like "2026-12-06 08:00:00_b1".
        """
        return f"{doseTuple[0]:04d}-{doseTuple[1]:02d}-{doseTuple[2]:02d} {doseTuple[3]:02d}:{doseTuple[4]:02d}:{doseTuple[5]:02d}_b{boxId}"

    def _graceSecondsForSlot(self, slot):
        """Calculate how many seconds the patient has to take a dose (shorter in DEMO_MODE).

        Multiplies the slot's grace minutes by config.TIME_SCALE_PER_MIN.
        Returns the grace window length in seconds.
        """
        return int(slot.get("graceMinutes", 30)) * config.TIME_SCALE_PER_MIN

    def _findNextCandidate(self, afterEpoch=None, includeLatched=True):
        """Search today and tomorrow's slots to find the soonest unhandled dose.

        Skips doses already marked done and doses whose grace window already passed.
        Returns (target_seconds, time_tuple, slot_dict), or (None, None, None) if empty.
        """
        if not self.slots:
            return (None, None, None)

        now = self._nowEpoch()
        ref = now if afterEpoch is None else afterEpoch
        tm = time.localtime(ref)
        best = None

        for dayOffset in (0, 1):
            baseTuple = (tm[0], tm[1], tm[2], 0, 0, 0, 0, 0)
            dayEpoch = time.mktime(baseTuple) + (dayOffset * 86400)
            dayTm = time.localtime(dayEpoch)

            for slot in self.slots:
                try:
                    hour, minute, sec = self._parseTimeStr(slot["time"])
                    boxId = int(slot.get("box", 1))
                except Exception:
                    continue

                candTuple = (dayTm[0], dayTm[1], dayTm[2], hour, minute, sec, 0, 0)
                candEpoch = time.mktime(candTuple)
                key = self._doseKey(candTuple, boxId)

                if key in self.handledDoseKeys:
                    continue
                if not includeLatched and self.latchedDoseTime is not None:
                    latchedKey = self._doseKey(self.latchedDoseTime, int(self.latchedSlot.get("box", 1)))
                    if key == latchedKey:
                        continue

                graceSec = self._graceSecondsForSlot(slot)
                # Keep slot if it is in the future OR currently due within its grace window
                if afterEpoch is None:
                    if candEpoch + graceSec <= now:
                        continue
                else:
                    if candEpoch <= afterEpoch:
                        continue

                if best is None or candEpoch < best[0]:
                    best = (candEpoch, candTuple, slot)

        return best if best is not None else (None, None, None)

    def loadFromFlash(self):
        """Read the saved schedule and completed-dose list from schedule.json on startup.

        Called in State 0 so the Pico still knows the schedule if Wi-Fi is temporarily down.
        """
        try:
            with open(self.flashPath, "r") as f:
                data = json.load(f)
            self.slots = data.get("slots", [])
            self.refillDate = data.get("refillDate", "")
            self.handledDoseKeys = set(data.get("handledDoseKeys", []))
            self.pendingPayload = data.get("pendingPayload", None)
            Log.i(f"MedicationSchedule loaded {len(self.slots)} slot(s) from flash")
        except Exception as e:
            Log.w(f"No saved schedule in flash ({e})")
            self.slots = []
            self.refillDate = ""
            self.handledDoseKeys = set()

    def saveToFlash(self):
        """Save the active schedule, pending update, and latest 30 done doses to schedule.json.

        Called whenever a schedule updates or a dose is marked finished.
        """
        try:
            keysList = sorted(list(self.handledDoseKeys))[-30:]
            self.handledDoseKeys = set(keysList)
            with open(self.flashPath, "w") as f:
                json.dump({
                    "slots": self.slots,
                    "refillDate": self.refillDate,
                    "handledDoseKeys": keysList,
                    "pendingPayload": self.pendingPayload
                }, f)
        except Exception as e:
            Log.e(f"MedicationSchedule save failed: {e}")

    def stagePending(self, data):
        """Hold onto a new schedule from the web portal until the Pico is idle to apply it.

        Saves to flash immediately so updates aren't lost if power goes out mid-dose.
        """
        self.pendingPayload = data
        self.saveToFlash()
        Log.i("MedicationSchedule staged pending schedule")

    def applyPendingIfAny(self):
        """Switch the staged schedule update into active use if one is waiting.

        Called when entering WaitNextDose (State 1), NoDosesLoaded (State 9), or State 0 sync.
        """
        if self.pendingPayload is not None:
            self.slots = self.pendingPayload.get("slots", [])
            self.refillDate = self.pendingPayload.get("refillDate", "")
            self.pendingPayload = None
            self.saveToFlash()
            Log.i(f"MedicationSchedule applied pending schedule ({len(self.slots)} slot(s))")

    def hasActiveSchedule(self):
        """Check whether at least one medication dose slot is currently loaded.

        Checked in State 0 after Wi-Fi sync to decide whether to wait or show "No schedule".
        Returns True if one or more slots exist, or False if empty.
        """
        return len(self.slots) > 0

    def latchCurrentDoseIfNeeded(self):
        """Lock in the active dose slot so later states remember which pill is being handled.

        Called when entering DoseDue (2), AwaitingConfirmation (3), or CloseLid (10).
        """
        if self.latchedSlot is not None and self.latchedDoseTime is not None:
            return
        _, candTuple, slot = self._findNextCandidate()
        if slot is not None:
            self.latchedSlot = slot
            self.latchedDoseTime = candTuple
            Log.i(f"Latched dose: box {self.getDueBox()} at {candTuple[3]:02d}:{candTuple[4]:02d}")

    def markCurrentDoseHandled(self):
        """Mark the current latched dose as finished so it will not alert again today.

        Called in Result states (5, 6, 7) or when a dose passes while empty in State 9.
        """
        if self.latchedSlot is None or self.latchedDoseTime is None:
            self.latchCurrentDoseIfNeeded()
        if self.latchedSlot is not None and self.latchedDoseTime is not None:
            key = self._doseKey(self.latchedDoseTime, int(self.latchedSlot.get("box", 1)))
            self.handledDoseKeys.add(key)
            self.latchedSlot = None
            self.latchedDoseTime = None
            self.saveToFlash()
            Log.i(f"Marked dose handled: {key}")

    def getSecondsUntilNextDose(self):
        """Count how many seconds until the next unhandled dose starts.

        Used to set dosetimer when entering WaitNextDose (State 1) or WrongTimeOpening (State 8).
        Returns seconds until due (0 if already due, or 3600 if no schedule is set).
        """
        targetEpoch, _, _ = self._findNextCandidate()
        if targetEpoch is None:
            return 3600
        diff = int(targetEpoch - self._nowEpoch())
        return 0 if diff <= 0 else diff

    def getSecondsUntilFollowingDose(self):
        """Count seconds until the next dose after the one currently latched.

        Used in CloseLid (State 10) to detect if another dose arrives before lids close.
        Returns seconds until the following dose, or 3600 if none exists.
        """
        if self.latchedDoseTime is None:
            return self.getSecondsUntilNextDose()
        latchedEpoch = time.mktime(self.latchedDoseTime)
        targetEpoch, _, _ = self._findNextCandidate(afterEpoch=latchedEpoch, includeLatched=False)
        if targetEpoch is None:
            return 3600
        diff = int(targetEpoch - self._nowEpoch())
        return 0 if diff <= 0 else diff

    def getRemainingGraceSeconds(self):
        """Calculate how many seconds are left before the current dose counts as missed.

        Used to start gracetimer in DoseDue (State 2) and Alert (State 4), and in State 10 guards.
        Returns remaining grace seconds (0 if already expired or unscheduled).
        """
        slot = self.latchedSlot
        doseTuple = self.latchedDoseTime
        if slot is None or doseTuple is None:
            _, doseTuple, slot = self._findNextCandidate()
        if slot is None or doseTuple is None:
            return 0
        graceEnd = time.mktime(doseTuple) + self._graceSecondsForSlot(slot)
        rem = int(graceEnd - self._nowEpoch())
        return rem if rem > 0 else 0

    def getMinutesLate(self):
        """Calculate how late the patient took the dose for logging to Google Sheets.

        Uses config.TIME_SCALE_PER_MIN so demo seconds convert into demo minutes.
        Returns integer minutes late (0 if taken on time or early).
        """
        if self.latchedDoseTime is None:
            return 0
        diffSec = self._nowEpoch() - time.mktime(self.latchedDoseTime)
        if diffSec <= 0:
            return 0
        return int(diffSec // config.TIME_SCALE_PER_MIN)

    def inEarlyWindow(self):
        """Check if it is close enough to dose time to allow opening the due box early.

        Used in WaitNextDose (State 1) so opening right before the alarm goes to Confirm.
        Returns True within config.EARLY_WINDOW_SEC before dose time, or False otherwise.
        """
        targetEpoch, _, _ = self._findNextCandidate()
        if targetEpoch is None:
            return False
        diff = targetEpoch - self._nowEpoch()
        return 0 <= diff <= config.EARLY_WINDOW_SEC

    def isDueBox(self, boxId):
        """Check whether the opened compartment number matches the dose that is due.

        Called when an LDR lid sensor trips to separate due_box_open from wrong_box_open.
        Returns True if the box numbers match, or False if not.
        """
        return self.getDueBox() == int(boxId)

    def getDueBox(self):
        """Get which compartment box (1, 2, or 3) holds the current or next due dose.

        Used to show "Open box X" on the LCD and check which LDR sensor we expect.
        Returns box number 1, 2, or 3 (defaults to 1 if unscheduled).
        """
        if self.latchedSlot is not None:
            return int(self.latchedSlot.get("box", 1))
        _, _, slot = self._findNextCandidate()
        return int(slot.get("box", 1)) if slot is not None else 1

    def getDueMedNames(self):
        """Get the medication names for the current or next scheduled dose.

        Shown scrolling on row 2 of the LCD and sent in Google Sheet logs and emails.
        Returns a comma-separated string of medicine names, or "Medication" if empty.
        """
        slot = self.latchedSlot
        if slot is None:
            _, _, slot = self._findNextCandidate()
        if slot is None:
            return "Medication"
        meds = slot.get("meds", "Medication")
        if isinstance(meds, list):
            return ", ".join(meds)
        return str(meds)

    def getCurrentDoseTime(self):
        """Get the scheduled local clock time of the latched or next due dose.

        Passed to CloudSync so Google Sheets records when the pill was due.
        Returns a local time tuple, or None if no dose is scheduled.
        """
        if self.latchedDoseTime is not None:
            return self.latchedDoseTime
        _, candTuple, _ = self._findNextCandidate()
        return candTuple

    def getNextTimeStr(self):
        """Get a human-friendly 12-hour text string for when the next dose is due.

        Shown on line 2 during WaitNextDose countdown and WrongTimeOpening warnings.
        Returns a string like "3:40 PM", or "--:--" if no schedule is set.
        """
        _, candTuple, _ = self._findNextCandidate()
        if candTuple is None:
            return "--:--"
        return self._formatTime12h(candTuple[3], candTuple[4])

    def formatCountdown(self):
        """Build the two-line countdown screen shown while waiting for the next dose.

        Called on WaitNextDose (State 1) entry and every displaytimer refresh.
        Returns a two-line 16-character LCD string, or "No schedule\nSet on web app".
        """
        if not self.hasActiveSchedule():
            return "No schedule\nSet on web app"
        secs = self.getSecondsUntilNextDose()
        box = self.getDueBox()
        hrs = secs // 3600
        mins = (secs % 3600) // 60
        remSecs = secs % 60
        if hrs > 0:
            line1 = f"Next:{hrs}h{mins:02d}m B{box}"
        else:
            line1 = f"Next:{mins}m{remSecs:02d}s B{box}"
        line2 = f"Due: {self.getNextTimeStr()}"
        return f"{line1[:16]}\n{line2[:16]}"


if __name__ == "__main__":
    sched = MedicationSchedule()
    now = time.localtime()
    soonEpoch = time.mktime(now) + 10
    soonTm = time.localtime(soonEpoch)
    sched.stagePending({
        "refillDate": "2026-12-20",
        "slots": [{
            "time": f"{soonTm[3]:02d}:{soonTm[4]:02d}:{soonTm[5]:02d}",
            "box": 2,
            "meds": ["Aspirin", "Vitamin D"],
            "graceMinutes": 30
        }]
    })
    sched.applyPendingIfAny()
    assert sched.hasActiveSchedule()
    assert sched.isDueBox(2) and not sched.isDueBox(1)
    assert sched.inEarlyWindow()
    print("Countdown:\n" + sched.formatCountdown())
    sched.latchCurrentDoseIfNeeded()
    print("Remaining grace (sec):", sched.getRemainingGraceSeconds())
    sched.markCurrentDoseHandled()
    Log.i("MedicationSchedule tests passed!")
