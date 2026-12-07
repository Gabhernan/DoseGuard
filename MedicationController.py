"""
# MedicationController.py
# Main controller and StateModel handler for the Smart Medication Dose Tracker.
# Stage 4 & 5: Complete hardware setup, timers, StateModel transitions,
# non-blocking helpers, and full stateEntered/stateLeft/stateDo/stateEvent handlers.
"""

import time
from machine import WDT
from Log import *
from StateModel import StateModel
from Button import Button
from Lights import Light, BLACK
from LightStrip import LightStrip
from Buzzer import PassiveBuzzer
from Displays import LCDDisplay
from Counters import SoftwareTimer, Time
from Net import Net

from FastAnalogSensor import FastAnalogSensor
from PillMeter import PillMeter
from MedicationSchedule import MedicationSchedule
from CloudSync import CloudSync
from HeartbeatMonitor import HeartbeatMonitor
from HttpClient import HttpClient
import config


# ==================== STATE CONSTANTS ====================
STATE_WAITING_FOR_SCHEDULE = 0
STATE_WAIT_NEXT_DOSE = 1
STATE_DOSE_DUE = 2
STATE_AWAITING_CONFIRMATION = 3
STATE_ALERT = 4
STATE_RESULT_TAKEN = 5
STATE_RESULT_CONFIRM_MISSED = 6
STATE_RESULT_MISSED = 7
STATE_WRONG_TIME_OPENING = 8
STATE_NO_DOSES_LOADED = 9
STATE_CLOSE_LID = 10


class MedicationController:
    """Main controller that owns all Pico hardware, timers, and state machine rules.

    Connects LEDs, buzzer, LCD screen, light sensors, button, schedule, supply meter,
    cloud sync, and heartbeat monitoring into an 11-state non-blocking loop.
    """

    def __init__(self):
        """Create all hardware drivers, timers, cloud helpers, and StateModel rules.

        Called once at startup in main.py. Raises an error if a hardware pin or LCD fails setup.
        """
        # 1. Domain & network objects
        self.net = Net()
        self.wdt = None
        self.schedule = MedicationSchedule()
        self.pillMeter = PillMeter(capacity=config.CAPACITY_DOSES)

        # 2. StateModel (11 states: 0..10)
        self.model = StateModel(11, self, debug=True)

        # 3. Hardware peripherals (controller owns everything via composition)
        self.confirmbtn = Button(config.CONFIRM_BTN_PIN, "confirmbtn", handler=None, lowActive=True)
        self.ldr1 = FastAnalogSensor(config.LDR1_PIN, "ldr1", config.LDR_LOW_ACTIVE, config.LDR1_THRESHOLD)
        self.ldr2 = FastAnalogSensor(config.LDR2_PIN, "ldr2", config.LDR_LOW_ACTIVE, config.LDR2_THRESHOLD)
        self.ldr3 = FastAnalogSensor(config.LDR3_PIN, "ldr3", config.LDR_LOW_ACTIVE, config.LDR3_THRESHOLD)

        self.greenLed = Light(config.GREEN_LED_PIN, "greenLed")
        self.yellowLed = Light(config.YELLOW_LED_PIN, "yellowLed")
        self.redLed = Light(config.RED_LED_PIN, "redLed")
        self.lightStrip = LightStrip(
            pin=config.LIGHT_STRIP_PIN,
            name="lightStrip",
            numleds=config.LIGHT_STRIP_NUM_LEDS,
            brightness=0.4
        )
        self.buzzer = PassiveBuzzer(config.BUZZER_PIN, "buzzer")
        self.lcd = LCDDisplay(sda=config.LCD_SDA_PIN, scl=config.LCD_SCL_PIN)

        # 4. StateModel timers (11 SoftwareTimers)
        self.wifiretrytimer = SoftwareTimer("wifiretrytimer", None)
        self.dosetimer = SoftwareTimer("dosetimer", None)
        self.displaytimer = SoftwareTimer("displaytimer", None)
        self.lidtimer = SoftwareTimer("lidtimer", None)
        self.remindertimer = SoftwareTimer("remindertimer", None)
        self.confirmtimer = SoftwareTimer("confirmtimer", None)
        self.gracetimer = SoftwareTimer("gracetimer", None)
        self.feedbacktimer = SoftwareTimer("feedbacktimer", None)
        self.warningtimer = SoftwareTimer("warningtimer", None)
        self.emptytonetimer = SoftwareTimer("emptytonetimer", None)
        self.emptyalarmtimer = SoftwareTimer("emptyalarmtimer", None)

        # 5. Cloud & Heartbeat subsystems (timers run outside StateModel via stateDo)
        self.httpClient = HttpClient(timeout=config.HTTP_TIMEOUT_SEC, feedWdt=self.feedWatchdog)
        self.cloudSync = CloudSync(
            deviceId=config.DEVICE_ID,
            appsScriptUrl=config.APPS_SCRIPT_URL,
            apiToken=config.API_TOKEN,
            pollIntervalSeconds=config.POLL_INTERVAL_SEC,
            net=self.net,
            schedule=self.schedule,
            pillMeter=self.pillMeter,
            model=self.model,
            httpClient=self.httpClient
        )
        self.heartbeat = HeartbeatMonitor(
            net=self.net,
            pingUrl=config.HEALTHCHECKS_URL,
            intervalSeconds=config.HEARTBEAT_INTERVAL_SEC,
            httpClient=self.httpClient
        )

        # 6. Controller state flags & non-blocking animation tracking
        self.timeSynced = False
        self.wdtEnabled = False
        self.isLate = False
        self.reminderCount = 0
        self.wrongTimeSoundActive = False
        self.openBoxes = {1: False, 2: False, 3: False}

        self._beepPattern = None
        self._beepStep = 0
        self._lastBeepTicks = 0
        self._lastLedTicks = 0
        self._lastMeterFlashTicks = 0
        self._meterFlashOn = True
        self._lastScrollTicks = 0
        self._scrollText = ""
        self._scrollPos = 0
        self._line1Cache = ""
        self._line2Cache = ""
        self._alertToneIndex = 0
        self._lastAlertToneTicks = 0
        self._warnPatternStep = 0
        self._lastWarnTicks = 0

        # 7. Register inputs, timers, custom events, and transitions on StateModel
        self._registerModelElements()
        self._registerTransitions()

    def _registerModelElements(self):
        """Register our button, 3 box light sensors, 11 timers, and custom events on StateModel.

        Called by __init__() so StateModel knows which hardware and events exist.
        """
        self.model.addButton(self.confirmbtn)
        self.model.addSensor(self.ldr1)
        self.model.addSensor(self.ldr2)
        self.model.addSensor(self.ldr3)

        for t in (
            self.wifiretrytimer,
            self.dosetimer,
            self.displaytimer,
            self.lidtimer,
            self.remindertimer,
            self.confirmtimer,
            self.gracetimer,
            self.feedbacktimer,
            self.warningtimer,
            self.emptytonetimer,
            self.emptyalarmtimer,
        ):
            self.model.addTimer(t)

        # Raw cloud & sync custom events
        self.model.addCustomEvent("wifi_ntp_synced")
        self.model.addCustomEvent("schedule_received")
        self.model.addCustomEvent("refill_received")

        # Sensor custom events (converted from ldr1..3_trip/untrip in stateEvent)
        self.model.addCustomEvent("due_box_open")
        self.model.addCustomEvent("wrong_box_open")
        self.model.addCustomEvent("all_boxes_closed")

        # Disambiguated custom events for guarded transitions
        self.model.addCustomEvent("startup_ready")
        self.model.addCustomEvent("startup_empty")
        self.model.addCustomEvent("dose_due_ready")
        self.model.addCustomEvent("dose_close_lid")
        self.model.addCustomEvent("dose_empty")
        self.model.addCustomEvent("closed_to_wait")
        self.model.addCustomEvent("closed_to_empty")
        self.model.addCustomEvent("grace_ok_closed")
        self.model.addCustomEvent("grace_expired_closed")
        self.model.addCustomEvent("escalate_alert")
        self.model.addCustomEvent("escalate_missed")
        self.model.addCustomEvent("feedback_ready")
        self.model.addCustomEvent("feedback_empty")

    def _registerTransitions(self):
        """Wire up all allowed state-to-state jumps across States 0 through 10.

        Called once by __init__() after registering custom events.
        """
        # State 0: WaitingForSchedule (guarded branches fired from stateEvent)
        self.model.addTransition(STATE_WAITING_FOR_SCHEDULE, ["startup_ready"], STATE_WAIT_NEXT_DOSE)
        self.model.addTransition(STATE_WAITING_FOR_SCHEDULE, ["startup_empty"], STATE_NO_DOSES_LOADED)

        # State 1: WaitNextDose
        self.model.addTransition(STATE_WAIT_NEXT_DOSE, ["dose_due_ready"], STATE_DOSE_DUE)
        self.model.addTransition(STATE_WAIT_NEXT_DOSE, ["dose_close_lid"], STATE_CLOSE_LID)
        self.model.addTransition(STATE_WAIT_NEXT_DOSE, ["dose_empty"], STATE_NO_DOSES_LOADED)
        self.model.addTransition(STATE_WAIT_NEXT_DOSE, ["due_box_open"], STATE_AWAITING_CONFIRMATION)
        self.model.addTransition(STATE_WAIT_NEXT_DOSE, ["wrong_box_open"], STATE_WRONG_TIME_OPENING)

        # State 8: WrongTimeOpening
        self.model.addTransition(STATE_WRONG_TIME_OPENING, ["closed_to_wait"], STATE_WAIT_NEXT_DOSE)
        self.model.addTransition(STATE_WRONG_TIME_OPENING, ["closed_to_empty", "dose_empty"], STATE_NO_DOSES_LOADED)
        self.model.addTransition(STATE_WRONG_TIME_OPENING, ["dose_close_lid"], STATE_CLOSE_LID)

        # State 10: CloseLid
        self.model.addTransition(STATE_CLOSE_LID, ["grace_ok_closed"], STATE_DOSE_DUE)
        self.model.addTransition(STATE_CLOSE_LID, ["grace_expired_closed", "dosetimer_timeout"], STATE_RESULT_MISSED)

        # State 2: DoseDue
        self.model.addTransition(STATE_DOSE_DUE, ["due_box_open"], STATE_AWAITING_CONFIRMATION)
        self.model.addTransition(STATE_DOSE_DUE, ["escalate_alert"], STATE_ALERT)
        self.model.addTransition(STATE_DOSE_DUE, ["escalate_missed", "gracetimer_timeout"], STATE_RESULT_MISSED)

        # State 4: Alert
        self.model.addTransition(STATE_ALERT, ["due_box_open"], STATE_AWAITING_CONFIRMATION)
        self.model.addTransition(STATE_ALERT, ["gracetimer_timeout"], STATE_RESULT_MISSED)

        # State 3: AwaitingConfirmation
        self.model.addTransition(STATE_AWAITING_CONFIRMATION, ["confirmbtn_press"], STATE_RESULT_TAKEN)
        self.model.addTransition(STATE_AWAITING_CONFIRMATION, ["confirmtimer_timeout"], STATE_RESULT_CONFIRM_MISSED)

        # States 5, 6, 7: Result States (only States 5 & 6 can empty PillMeter)
        for resState in (STATE_RESULT_TAKEN, STATE_RESULT_CONFIRM_MISSED):
            self.model.addTransition(resState, ["feedback_ready"], STATE_WAIT_NEXT_DOSE)
            self.model.addTransition(resState, ["feedback_empty"], STATE_NO_DOSES_LOADED)
        self.model.addTransition(STATE_RESULT_MISSED, ["feedback_ready"], STATE_WAIT_NEXT_DOSE)

        # State 9: NoDosesLoaded
        self.model.addTransition(STATE_NO_DOSES_LOADED, ["refill_received"], STATE_WAIT_NEXT_DOSE)

    # ==================== WIFI, NTP & WATCHDOG HELPERS ====================

    def attemptWifiAndNtp(self):
        """Connect to Wi-Fi, set the Pico's clock from the internet, and start cloud services.

        Called in State 0 on entry and Wi-Fi retries; logs a warning if Wi-Fi is offline so
        wifiretrytimer can try again later.
        """
        try:
            if not self.net.isConnected():
                self.net.connect(config.WIFI_SSID, config.WIFI_PASSWORD, max_wait=5)
            if self.net.isConnected():
                tm = self.net.updateTime(config.NTP_STD_OFFSET)
                if tm and tm[0] >= 2024:
                    self.timeSynced = True
                    self.cloudSync.setTimeSynced(True)
                    self.heartbeat.setTimeSynced(True)
                    self.enableWatchdogOnce()
                    self.model.processEvent("wifi_ntp_synced")
                    return
        except Exception as e:
            Log.w(f"Wi-Fi/NTP sync not ready yet: {e}")

    def attemptWifiAndNtpIfNeeded(self):
        """Finish clock setup in State 0 if Wi-Fi connects between retry timers.

        Called repeatedly inside stateDo(0) until timeSynced becomes True.
        """
        if not self.timeSynced and self.net.isConnected():
            self.attemptWifiAndNtp()

    def enableWatchdogOnce(self):
        """Turn on the Pico's auto-reboot safety timer once after Wi-Fi is working.

        Only runs when ENABLE_WATCHDOG is True in config.py and keeps the timeout between
        5000 and 8300 milliseconds so slow Wi-Fi replies don't trigger false reboots.
        """
        if config.ENABLE_WATCHDOG and not self.wdtEnabled:
            try:
                # RP2040 WDT takes milliseconds (5000..8388ms). Clamp low/high values safely.
                wdtMs = int(config.WATCHDOG_TIMEOUT_MS)
                if wdtMs < 5000:
                    Log.w(f"WATCHDOG_TIMEOUT_MS ({wdtMs}) too low for HTTPS TLS; raising to 8000ms")
                    wdtMs = 8000
                elif wdtMs > 8300:
                    Log.w(f"WATCHDOG_TIMEOUT_MS ({wdtMs}) exceeds RP2040 ~8.38s max; clamping to 8300ms")
                    wdtMs = 8300
                self.wdt = WDT(timeout=wdtMs)
                self.wdtEnabled = True
                Log.i(f"Watchdog enabled ({wdtMs}ms)")
            except Exception as e:
                Log.e(f"Could not enable WDT: {e}")

    def feedWatchdog(self):
        """Tell the hardware watchdog timer the program is still alive so it won't reboot.

        Called at the end of every stateDo() cycle and during long HTTP calls.
        """
        if self.wdt is not None:
            self.wdt.feed()

    # ==================== BOX / LDR HELPERS ====================

    def anyBoxOpen(self):
        """Check whether at least one of the three pill box lids is currently open.

        Used for LCD lid prompts and deciding between DoseDue (2) and CloseLid (10).
        Returns True if any lid is open, or False if all are closed.
        """
        return self.openBoxes[1] or self.openBoxes[2] or self.openBoxes[3]

    def allBoxesClosed(self):
        """Check whether every pill box lid is shut right now.

        Used to leave WrongTimeOpening (State 8) or CloseLid (State 10).
        Returns True when all three lids are closed, or False if any is open.
        """
        return not self.anyBoxOpen()

    def dueBoxIsOpen(self):
        """Check whether the compartment assigned to the current dose is open.

        Prevents confirming a dose if the user hasn't opened the right box first.
        Returns True if the due box is open, or False if closed.
        """
        dueBox = self.schedule.getDueBox()
        return self.openBoxes.get(dueBox, False)

    def openBoxesStr(self):
        """List which compartment numbers are open so we can show them on the LCD.

        Used in "Close box ..." prompts whenever one or more lids remain open.
        Returns a comma-separated string like "1,3", or "" if all closed.
        """
        opened = [str(b) for b in (1, 2, 3) if self.openBoxes[b]]
        return ",".join(opened) if opened else ""

    # ==================== SUPPLY METER STRIP HELPERS ====================

    def updateMeterStrip(self):
        """Refresh the 8-LED strip color and number of lit pixels from PillMeter.

        Called whenever doses are loaded, consumed, or refilled.
        """
        level = self.pillMeter.getLightLevel()
        color = self.pillMeter.getMeterColor()
        self._meterFlashOn = True
        self._lastMeterFlashTicks = time.ticks_ms()
        self.lightStrip.setColor(color, level)

    def updateMeterFlashNonBlocking(self):
        """Blink the red light strip twice a second (1 Hz) when supply is down to 1 or 0.

        Called every loop tick in stateDo() without using sleep().
        """
        if not self.pillMeter.isFlashing():
            return
        now = time.ticks_ms()
        if time.ticks_diff(now, self._lastMeterFlashTicks) >= 500:  # 1 Hz
            self._lastMeterFlashTicks = now
            self._meterFlashOn = not self._meterFlashOn
            if self._meterFlashOn:
                self.lightStrip.setColor(self.pillMeter.getMeterColor(), self.pillMeter.getLightLevel())
            else:
                self.lightStrip.setColor(BLACK, 0)

    # ==================== NON-BLOCKING LCD HELPERS ====================

    def _lcdWriteRow(self, row, text):
        """Write one line of up to 16 characters onto the LCD, padding spaces to clear old text.

        Used internally by lcdShowLines() and marquee scrolling.
        """
        padded = (str(text) + " " * 16)[:16]
        self.lcd.showText(padded, row=row, col=0)

    def lcdShowLines(self, line1, line2=""):
        """Show two lines on the LCD screen, skipping redraws if the text hasn't changed.

        Prevents screen flicker during the fast 50ms main loop.
        """
        if line1 != self._line1Cache:
            self._line1Cache = line1
            self._lcdWriteRow(0, line1)
        if line2 != self._line2Cache:
            self._line2Cache = line2
            self._lcdWriteRow(1, line2)

    def _lcdShowMessage(self, msg):
        """Split a message on newline ("\n") and show it across both LCD rows.

        Convenience helper used across stateEntered() and stateEvent().
        """
        parts = str(msg).split("\n")
        line1 = parts[0] if len(parts) > 0 else ""
        line2 = parts[1] if len(parts) > 1 else ""
        self.lcdShowLines(line1, line2)

    def startNonBlockingScrollLine2(self, text):
        """Show medicine names on the bottom LCD row and start scrolling if over 16 letters.

        Called when entering DoseDue (State 2) or Alert (State 4).
        """
        text = str(text)
        if len(text) <= 16:
            self._scrollText = ""
            self._lcdWriteRow(1, text)
            self._line2Cache = text
        else:
            self._scrollText = text + "   "
            self._scrollPos = 0
            self._lastScrollTicks = time.ticks_ms()
            window = self._scrollText[:16]
            self._line2Cache = window
            self._lcdWriteRow(1, window)

    def scrollLine2NonBlocking(self):
        """Shift long medicine names one letter left every 350ms without pausing the loop.

        Called repeatedly inside stateDo() during DoseDue (2) and Alert (4).
        """
        if not self._scrollText:
            return
        now = time.ticks_ms()
        if time.ticks_diff(now, self._lastScrollTicks) >= 350:
            self._lastScrollTicks = now
            self._scrollPos = (self._scrollPos + 1) % len(self._scrollText)
            doubled = self._scrollText + self._scrollText
            window = doubled[self._scrollPos:self._scrollPos + 16]
            self._line2Cache = window
            self._lcdWriteRow(1, window)

    # ==================== NON-BLOCKING LED & BUZZER HELPERS ====================

    def flashRedNonBlocking(self, hz=1.0):
        """Blink the red LED on and off smoothly without using sleep().

        Called inside stateDo() at 1 Hz in Alert (State 4) and 3 Hz in WrongTimeOpening (8).
        """
        halfPeriodMs = int(500 / hz)
        now = time.ticks_ms()
        if time.ticks_diff(now, self._lastLedTicks) >= halfPeriodMs:
            self._lastLedTicks = now
            self.redLed.flip()

    def triggerReminderBeepBurst(self):
        """Start a short 3-beep reminder sound without pausing the program.

        Called on DoseDue (State 2) entry and first reminder timeouts; updateBeepsNonBlocking()
        turns the tone off and on in the background.
        """
        self._beepPattern = "reminder"
        self._beepStep = 0
        self._lastBeepTicks = time.ticks_ms()
        self.buzzer.play(800)

    def triggerWrongBoxBeepBurst(self):
        """Start two quick warning beeps when the patient opens the wrong compartment.

        Called during DoseDue (2), AwaitingConfirmation (3), and Alert (4).
        """
        self._beepPattern = "wrong_box"
        self._beepStep = 0
        self._lastBeepTicks = time.ticks_ms()
        self.buzzer.play(950)

    def triggerShortChirp(self):
        """Play a brief gentle chirp to remind the user a compartment lid is still open.

        Called when lidtimer expires in WaitNextDose (State 1) or CloseLid (State 10).
        """
        self._beepPattern = "short"
        self._beepStep = 0
        self._lastBeepTicks = time.ticks_ms()
        self.buzzer.play(650)

    def triggerShortBeep(self):
        """Play a brief beep on result screens (States 5, 6, 7) if a lid was left open.

        Called from _handleResultEntry() when anyBoxOpen() is True.
        """
        self._beepPattern = "short"
        self._beepStep = 0
        self._lastBeepTicks = time.ticks_ms()
        self.buzzer.play(600)

    def updateBeepsNonBlocking(self):
        """Step through timed on/off beep bursts in the background without sleeping.

        Called every loop tick inside stateDo() whenever a burst is active.
        """
        if self._beepPattern is None:
            return
        now = time.ticks_ms()
        elapsed = time.ticks_diff(now, self._lastBeepTicks)

        if self._beepPattern == "short":
            if elapsed >= 150:
                self.buzzer.stop()
                self._beepPattern = None
        elif self._beepPattern == "wrong_box":
            # Steps: 0=beep1(120ms), 1=gap(100ms), 2=beep2(120ms) -> stop
            durations = (120, 100, 120)
            if elapsed >= durations[self._beepStep]:
                self._lastBeepTicks = now
                self._beepStep += 1
                if self._beepStep >= len(durations):
                    self.buzzer.stop()
                    self._beepPattern = None
                elif self._beepStep % 2 == 1:
                    self.buzzer.stop()
                else:
                    self.buzzer.play(950)
        elif self._beepPattern == "reminder":
            # Steps: 0=beep1(160ms), 1=gap(120ms), 2=beep2(160ms), 3=gap(120ms), 4=beep3(160ms)
            durations = (160, 120, 160, 120, 160)
            if elapsed >= durations[self._beepStep]:
                self._lastBeepTicks = now
                self._beepStep += 1
                if self._beepStep >= len(durations):
                    self.buzzer.stop()
                    self._beepPattern = None
                elif self._beepStep % 2 == 1:
                    self.buzzer.stop()
                else:
                    self.buzzer.play(800)

    def playIncreasingToneNonBlocking(self):
        """Play a rising-pitch alarm tone repeatedly while in Alert (State 4).

        Pauses automatically if a wrong-box beep burst is playing, without blocking the loop.
        """
        if self._beepPattern is not None:
            return  # Do not interrupt a wrong-box burst
        tonesList = (500, 650, 800, 950, 1100, 0)  # 0 = brief pause before repeating
        now = time.ticks_ms()
        if time.ticks_diff(now, self._lastAlertToneTicks) >= 250:
            self._lastAlertToneTicks = now
            freq = tonesList[self._alertToneIndex]
            self._alertToneIndex = (self._alertToneIndex + 1) % len(tonesList)
            if freq == 0:
                self.buzzer.stop()
            else:
                self.buzzer.play(freq)

    def playTwoBeepsPauseNonBlocking(self):
        """Repeat a double-beep warning sound in WrongTimeOpening (State 8).

        Stops once warningtimer expires even if the user hasn't closed the lid yet.
        """
        durations = (140, 110, 140, 600)  # beep1, gap, beep2, pause
        now = time.ticks_ms()
        if time.ticks_diff(now, self._lastWarnTicks) >= durations[self._warnPatternStep]:
            self._lastWarnTicks = now
            self._warnPatternStep = (self._warnPatternStep + 1) % len(durations)
            if self._warnPatternStep in (0, 2):
                self.buzzer.play(950)
            else:
                self.buzzer.stop()

    # ==================== INTERNAL STATE HELPERS ====================

    def _lcdClear(self):
        """Wipe the LCD screen and forget cached text so the next screen redraws cleanly.

        Called when leaving WaitingForSchedule (0) and Result states (5, 6, 7).
        """
        self.lcd.clear()
        self._line1Cache = ""
        self._line2Cache = ""
        self._scrollText = ""

    def _stopBuzzer(self):
        """Turn off the buzzer right away and cancel any in-progress beep burst.

        Called during state transitions so old alarms never carry into the next state.
        """
        self._beepPattern = None
        self.buzzer.stop()

    def _handleResultEntry(self, logStatus, minsLate, titleLine, closedLine2, consumeDose=True):
        """Run the shared steps for Result states 5, 6, and 7: log dose, update meter, show result.

        Only subtracts from PillMeter when consumeDose is True (States 5 and 6), prompts if a
        lid is open, and starts the 5-second feedbacktimer.
        """
        self.cloudSync.sendDoseLog(
            self.schedule.getDueMedNames(),
            self.schedule.getCurrentDoseTime(),
            Time.getTime(),
            logStatus,
            minsLate,
        )
        if consumeDose:
            self.pillMeter.consumeDose()
            self.updateMeterStrip()
            self.cloudSync.sendRefillAlertIfNeeded(self.pillMeter)
        self.schedule.markCurrentDoseHandled()

        if self.anyBoxOpen():
            self.lcdShowLines(titleLine, "Close box " + self.openBoxesStr())
            self.triggerShortBeep()
        else:
            self.lcdShowLines(titleLine, closedLine2)
        self.feedbacktimer.start(config.FEEDBACK_SEC)

    def _handleLdrEvent(self, state, event):
        """Track lid sensors opening/closing and translate them into StateModel custom events.

        Updates openBoxes and fires due_box_open, wrong_box_open, or closed-lid transitions
        based on the active state and schedule. Returns True so raw ldr events are handled.
        """
        boxId = int(event[3])
        isTrip = event.endswith("_trip")
        self.openBoxes[boxId] = isTrip

        if isTrip:
            if state == STATE_WAIT_NEXT_DOSE:
                if self.schedule.isDueBox(boxId) and self.schedule.inEarlyWindow() and not self.pillMeter.isEmpty():
                    self.model.processEvent("due_box_open")
                elif not self.pillMeter.isEmpty():
                    self.model.processEvent("wrong_box_open")
            elif state in (STATE_DOSE_DUE, STATE_ALERT):
                if self.schedule.isDueBox(boxId):
                    self.model.processEvent("due_box_open")
                else:
                    self.lcdShowLines("Wrong box! Open " + str(self.schedule.getDueBox()), self._line2Cache)
                    self.triggerWrongBoxBeepBurst()
            elif state == STATE_AWAITING_CONFIRMATION:
                if not self.schedule.isDueBox(boxId):
                    self._lcdShowMessage("Wrong box! Confirm\nbox " + str(self.schedule.getDueBox()))
                    self.triggerWrongBoxBeepBurst()
            elif state == STATE_WRONG_TIME_OPENING:
                self._lcdShowMessage("DO NOT TAKE DOSE\nClose box " + self.openBoxesStr())
                self.cloudSync.sendEvent("wrong_time_opening", "", None, Time.getTime())
            elif state == STATE_NO_DOSES_LOADED:
                self._lcdShowMessage("Out of doses\nRefill needed")
            elif state == STATE_CLOSE_LID:
                self._lcdShowMessage("Close box " + self.openBoxesStr())
            return True

        # Raw *_untrip event (a lid was closed)
        allClosed = self.allBoxesClosed()
        if state == STATE_WAIT_NEXT_DOSE:
            if allClosed:
                self.lidtimer.cancel()
                self._lcdShowMessage(self.schedule.formatCountdown())
            else:
                self._lcdShowMessage("Close box " + self.openBoxesStr())
        elif state == STATE_DOSE_DUE:
            self.lcdShowLines("Open box " + str(self.schedule.getDueBox()), self._line2Cache)
        elif state == STATE_WRONG_TIME_OPENING:
            if allClosed:
                target = "closed_to_empty" if self.pillMeter.isEmpty() else "closed_to_wait"
                self.model.processEvent(target)
            else:
                self._lcdShowMessage("DO NOT TAKE DOSE\nClose box " + self.openBoxesStr())
        elif state == STATE_NO_DOSES_LOADED:
            if allClosed:
                self._lcdShowMessage("No doses loaded\nRefill needed")
        elif state == STATE_CLOSE_LID:
            if allClosed:
                target = "grace_expired_closed" if self.schedule.getRemainingGraceSeconds() <= 0 else "grace_ok_closed"
                self.model.processEvent(target)
            else:
                self._lcdShowMessage("Close box " + self.openBoxesStr())
        return True

    # ==================== STATEMODEL HANDLERS (STAGE 5) ====================

    def stateEntered(self, state, event):
        """Set up lights, screen text, sounds, cloud logs, and timers when entering a state.

        Called automatically by StateModel whenever the tracker enters States 0 through 10.
        """
        if state == STATE_WAITING_FOR_SCHEDULE:
            self.greenLed.off()
            self.yellowLed.off()
            self.redLed.off()
            self._stopBuzzer()
            self.schedule.loadFromFlash()
            self.pillMeter.loadFromFlash()
            self.updateMeterStrip()
            self._lcdShowMessage("Connecting WiFi\n& syncing time")
            self.wifiretrytimer.start(config.WIFI_RETRY_SEC)
            self.attemptWifiAndNtp()

        elif state == STATE_WAIT_NEXT_DOSE:
            self.isLate = False
            self.schedule.applyPendingIfAny()
            self.pillMeter.applyPendingRefill()
            self.greenLed.on()
            self.yellowLed.off()
            self.redLed.off()
            self._stopBuzzer()
            self.updateMeterStrip()
            self.dosetimer.start(self.schedule.getSecondsUntilNextDose())
            self.displaytimer.start(config.DISPLAY_REFRESH_SEC)
            if self.anyBoxOpen():
                self._lcdShowMessage("Close box " + self.openBoxesStr())
                self.lidtimer.start(config.LID_CHIRP_SEC)
            else:
                self._lcdShowMessage(self.schedule.formatCountdown())

        elif state == STATE_DOSE_DUE:
            self.redLed.on()
            self.schedule.latchCurrentDoseIfNeeded()
            self.triggerReminderBeepBurst()
            self.lcdShowLines("Open box " + str(self.schedule.getDueBox()), "")
            self.startNonBlockingScrollLine2(self.schedule.getDueMedNames())
            self.reminderCount = 1
            self.remindertimer.start(config.REMINDER_INTERVAL_SEC)
            self.gracetimer.start(self.schedule.getRemainingGraceSeconds())

        elif state == STATE_AWAITING_CONFIRMATION:
            self.yellowLed.on()
            self._stopBuzzer()
            self.schedule.latchCurrentDoseIfNeeded()
            self._lcdShowMessage("Box " + str(self.schedule.getDueBox()) + " opened\nPress confirm")
            self.confirmtimer.start(config.CONFIRM_TIMEOUT_SEC)

        elif state == STATE_ALERT:
            self.isLate = True
            self._alertToneIndex = 0
            self._lastAlertToneTicks = 0
            self.cloudSync.sendEvent(
                "alert",
                self.schedule.getDueMedNames(),
                self.schedule.getCurrentDoseTime(),
                Time.getTime(),
            )
            self.lcdShowLines("ALERT Open box " + str(self.schedule.getDueBox()), "")
            self.startNonBlockingScrollLine2(self.schedule.getDueMedNames())
            self.gracetimer.start(self.schedule.getRemainingGraceSeconds())

        elif state == STATE_RESULT_TAKEN:
            status = "late" if self.isLate else "on_time"
            minsLate = self.schedule.getMinutesLate() if self.isLate else 0
            self._handleResultEntry(status, minsLate, "Dose " + status + "!", "")

        elif state == STATE_RESULT_CONFIRM_MISSED:
            self._handleResultEntry("confirmation_missed", 0, "Confirm missed!", "")

        elif state == STATE_RESULT_MISSED:
            self._handleResultEntry("missed", 0, "Dose missed!", "Caregiver emailed", consumeDose=False)

        elif state == STATE_WRONG_TIME_OPENING:
            self.wrongTimeSoundActive = True
            self._warnPatternStep = 0
            self._lastWarnTicks = 0
            self._lcdShowMessage("DO NOT TAKE DOSE\nNext: " + self.schedule.getNextTimeStr())
            self.cloudSync.sendEvent("wrong_time_opening", "", None, Time.getTime())
            self.warningtimer.start(config.WARNING_SOUND_SEC)
            self.dosetimer.start(self.schedule.getSecondsUntilNextDose())

        elif state == STATE_NO_DOSES_LOADED:
            self.greenLed.off()
            self.yellowLed.off()
            self.redLed.off()
            self.schedule.applyPendingIfAny()
            self._lcdShowMessage("No doses loaded\nRefill needed")
            self.updateMeterStrip()
            self.cloudSync.sendEvent("empty", "", None, Time.getTime())
            self.buzzer.play(250)
            self.emptytonetimer.start(config.EMPTY_TONE_SEC)
            self.emptyalarmtimer.start(config.EMPTY_ALARM_REPEAT_SEC)
            self.dosetimer.start(self.schedule.getSecondsUntilNextDose())

        elif state == STATE_CLOSE_LID:
            self.greenLed.off()
            self.yellowLed.off()
            self.redLed.off()
            self._stopBuzzer()
            self.schedule.latchCurrentDoseIfNeeded()
            self._lcdShowMessage("Close box " + self.openBoxesStr())
            self.lidtimer.start(config.LID_CHIRP_SEC)
            self.dosetimer.start(self.schedule.getSecondsUntilFollowingDose())

    def stateLeft(self, state, event):
        """Turn off state lights, stop sounds, and cancel timers when leaving a state.

        Called automatically by StateModel right before switching to the next state.
        """
        if state == STATE_WAITING_FOR_SCHEDULE:
            self.wifiretrytimer.cancel()
            self._lcdClear()

        elif state == STATE_WAIT_NEXT_DOSE:
            self.greenLed.off()
            self._stopBuzzer()
            self.dosetimer.cancel()
            self.displaytimer.cancel()
            self.lidtimer.cancel()

        elif state == STATE_DOSE_DUE:
            self.redLed.off()
            self._stopBuzzer()
            self.remindertimer.cancel()
            self.gracetimer.cancel()
            self._scrollText = ""

        elif state == STATE_AWAITING_CONFIRMATION:
            self.yellowLed.off()
            self._stopBuzzer()
            self.confirmtimer.cancel()

        elif state == STATE_ALERT:
            self.redLed.off()
            self._stopBuzzer()
            self.gracetimer.cancel()
            self._scrollText = ""

        elif state in (STATE_RESULT_TAKEN, STATE_RESULT_CONFIRM_MISSED, STATE_RESULT_MISSED):
            self._stopBuzzer()
            self.feedbacktimer.cancel()
            self._lcdClear()

        elif state == STATE_WRONG_TIME_OPENING:
            self.redLed.off()
            self._stopBuzzer()
            self.warningtimer.cancel()
            self.dosetimer.cancel()

        elif state == STATE_NO_DOSES_LOADED:
            self._stopBuzzer()
            self.emptytonetimer.cancel()
            self.emptyalarmtimer.cancel()
            self.dosetimer.cancel()

        elif state == STATE_CLOSE_LID:
            self._stopBuzzer()
            self.lidtimer.cancel()
            self.dosetimer.cancel()

    def stateDo(self, state):
        """Run background checks 20 times a second: LED flashes, LCD scroll, web poll, ping, watchdog.

        Called every 50ms by StateModel while staying completely non-blocking.
        """
        self.updateMeterFlashNonBlocking()

        if state == STATE_WAITING_FOR_SCHEDULE:
            self.attemptWifiAndNtpIfNeeded()
            self.cloudSync.checkPollIfTimeSynced()
            self.heartbeat.checkIfTimeSynced()
        else:
            if state == STATE_DOSE_DUE:
                self.scrollLine2NonBlocking()
            elif state == STATE_ALERT:
                self.flashRedNonBlocking(1.0)
                self.playIncreasingToneNonBlocking()
                self.scrollLine2NonBlocking()
            elif state == STATE_WRONG_TIME_OPENING:
                self.flashRedNonBlocking(3.0)
                if self.wrongTimeSoundActive:
                    self.playTwoBeepsPauseNonBlocking()

            if state != STATE_NO_DOSES_LOADED:
                self.updateBeepsNonBlocking()
            self.cloudSync.checkPoll()
            self.heartbeat.check()

        self.feedWatchdog()

    def stateEvent(self, state, event):
        """Handle events not wired as direct transitions by checking guards and firing custom events.

        Called by StateModel for raw LDR edges, guarded timer timeouts, and web sync events.
        Returns True if this method handled the event, or False if ignored.
        """
        if event.startswith("ldr"):
            return self._handleLdrEvent(state, event)

        if state == STATE_WAITING_FOR_SCHEDULE:
            if event == "wifiretrytimer_timeout":
                if not self.net.isConnected() or not self.timeSynced:
                    self.wifiretrytimer.start(config.WIFI_RETRY_SEC)
                    self.attemptWifiAndNtp()
                return True
            if event == "wifi_ntp_synced":
                self.schedule.applyPendingIfAny()
                if not self.schedule.hasActiveSchedule():
                    self._lcdShowMessage("No schedule\nSet on web app")
                elif self.pillMeter.isEmpty() and not self.pillMeter.hasPendingRefill():
                    self.model.processEvent("startup_empty")
                else:
                    self.model.processEvent("startup_ready")
                return True
            if event == "schedule_received":
                self.schedule.applyPendingIfAny()
                if self.timeSynced and self.schedule.hasActiveSchedule():
                    target = (
                        "startup_empty"
                        if (self.pillMeter.isEmpty() and not self.pillMeter.hasPendingRefill())
                        else "startup_ready"
                    )
                    self.model.processEvent(target)
                return True

        elif state == STATE_WAIT_NEXT_DOSE:
            if event == "displaytimer_timeout":
                if self.anyBoxOpen():
                    self._lcdShowMessage("Close box " + self.openBoxesStr())
                else:
                    self._lcdShowMessage(self.schedule.formatCountdown())
                self.displaytimer.start(config.DISPLAY_REFRESH_SEC)
                return True
            if event == "lidtimer_timeout":
                if self.anyBoxOpen():
                    self.triggerShortChirp()
                    self.lidtimer.start(config.LID_CHIRP_SEC)
                return True
            if event == "schedule_received":
                self.schedule.applyPendingIfAny()
                self.dosetimer.start(self.schedule.getSecondsUntilNextDose())
                if self.allBoxesClosed():
                    self._lcdShowMessage(self.schedule.formatCountdown())
                return True
            if event == "refill_received":
                self.pillMeter.applyPendingRefill()
                self.updateMeterStrip()
                return True
            if event == "dosetimer_timeout":
                if self.pillMeter.isEmpty():
                    self.model.processEvent("dose_empty")
                elif self.anyBoxOpen():
                    self.model.processEvent("dose_close_lid")
                else:
                    self.model.processEvent("dose_due_ready")
                return True

        elif state == STATE_DOSE_DUE:
            if event == "remindertimer_timeout":
                if self.reminderCount < 3:
                    self.triggerReminderBeepBurst()
                    self.reminderCount += 1
                    self.remindertimer.start(config.REMINDER_INTERVAL_SEC)
                elif self.schedule.getRemainingGraceSeconds() <= 0:
                    self.model.processEvent("escalate_missed")
                else:
                    self.model.processEvent("escalate_alert")
                return True
            if event == "confirmbtn_press" and not self.dueBoxIsOpen():
                self._lcdShowMessage("Open box " + str(self.schedule.getDueBox()) + "\nfirst!")
                return True
            if event == "refill_received":
                self.pillMeter.applyPendingRefill()
                self.updateMeterStrip()
                return True

        elif state in (STATE_AWAITING_CONFIRMATION, STATE_ALERT):
            if event == "refill_received":
                self.pillMeter.applyPendingRefill()
                self.updateMeterStrip()
                return True

        elif state in (STATE_RESULT_TAKEN, STATE_RESULT_CONFIRM_MISSED, STATE_RESULT_MISSED):
            if event == "feedbacktimer_timeout":
                if self.pillMeter.isEmpty() and not self.pillMeter.hasPendingRefill():
                    self.model.processEvent("feedback_empty")
                else:
                    self.model.processEvent("feedback_ready")
                return True
            if event == "refill_received":
                # Staged on PillMeter; applied upon entering State 1 via feedback_ready
                return True

        elif state == STATE_WRONG_TIME_OPENING:
            if event == "warningtimer_timeout":
                self.wrongTimeSoundActive = False
                self._stopBuzzer()
                return True
            if event == "dosetimer_timeout":
                target = "dose_empty" if self.pillMeter.isEmpty() else "dose_close_lid"
                self.model.processEvent(target)
                return True
            if event == "refill_received":
                self.pillMeter.applyPendingRefill()
                self.updateMeterStrip()
                return True

        elif state == STATE_NO_DOSES_LOADED:
            if event == "emptytonetimer_timeout":
                self._stopBuzzer()
                return True
            if event == "emptyalarmtimer_timeout":
                self.buzzer.play(250)
                self.emptytonetimer.start(config.EMPTY_TONE_SEC)
                self.emptyalarmtimer.start(config.EMPTY_ALARM_REPEAT_SEC)
                return True
            if event == "dosetimer_timeout":
                self.cloudSync.sendDoseLog(
                    self.schedule.getDueMedNames(),
                    self.schedule.getCurrentDoseTime(),
                    Time.getTime(),
                    "missed - no doses loaded",
                    0,
                )
                self.schedule.markCurrentDoseHandled()
                self.dosetimer.start(self.schedule.getSecondsUntilNextDose())
                return True
            if event == "schedule_received":
                self.schedule.applyPendingIfAny()
                self.dosetimer.start(self.schedule.getSecondsUntilNextDose())
                return True

        elif state == STATE_CLOSE_LID:
            if event == "lidtimer_timeout":
                self.triggerShortChirp()
                self.lidtimer.start(config.LID_CHIRP_SEC)
                return True
            if event == "refill_received":
                self.pillMeter.applyPendingRefill()
                self.updateMeterStrip()
                return True

        return False

    def run(self):
        """Start the non-blocking main loop checking sensors, timers, and buttons every 50ms.

        Called once from main.py and runs continuously until stopped. Re-raises unexpected
        hardware errors if they occur inside the loop.
        """
        self.model.run(delay=0.05)


if __name__ == "__main__":
    # Stage 4 Hardware Smoke Test: LEDs, LightStrip, PassiveBuzzer, LCD, Button, 3 LDRs
    mc = MedicationController()
    Log.i("Testing LEDs...")
    for led in (mc.greenLed, mc.yellowLed, mc.redLed):
        led.on()
        time.sleep(0.25)
        led.off()

    Log.i("Testing LightStrip levels (3=Green, 2=Yellow, 1=Red)...")
    for remaining in (3, 2, 1, 0):
        mc.pillMeter.remainingDoses = remaining
        mc.updateMeterStrip()
        time.sleep(0.5)
    mc.lightStrip.setColor(BLACK, 0)

    Log.i("Testing non-blocking LCD scroll & buzzer burst (4s)...")
    mc.lcdShowLines("Open box 2", "")
    mc.startNonBlockingScrollLine2("Aspirin 81mg, Metformin 500mg, Vitamin D")
    mc.triggerWrongBoxBeepBurst()
    t0 = time.ticks_ms()
    while time.ticks_diff(time.ticks_ms(), t0) < 4000:
        mc.scrollLine2NonBlocking()
        mc.updateBeepsNonBlocking()
        time.sleep(0.05)
    mc.buzzer.stop()
    mc.lcd.clear()
    Log.i("Stage 4 hardware smoke test complete!")
