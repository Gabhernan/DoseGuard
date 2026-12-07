"""
# PillMeter.py
# Pure domain class tracking remaining doses (3-dose capacity), flash persistence,
# pending refills, and supply-meter display values (no hardware references).
"""

import json
from Log import *

# RGB tuples matching PicoLibrary Lights.py constants
COLOR_GREEN = (0, 255, 0)
COLOR_YELLOW = (255, 200, 0)
COLOR_RED = (255, 0, 0)


class PillMeter:
    """Tracks how many doses are left in the pill box (up to 3) and picks light colors.

    Saves the pill count to flash memory so unplugging the Pico doesn't lose track,
    and never touches LED hardware directly.
    """

    def __init__(self, capacity=3):
        """Set up a full pill counter and flash save file path.

        Called once when MedicationController starts up using CAPACITY_DOSES from config.py.
        """
        self.capacity = capacity
        self.remainingDoses = capacity
        self.pendingRefill = False
        self.flashPath = "pillmeter.json"

    def loadFromFlash(self):
        """Read the saved pill count and pending refill flag from pillmeter.json.

        Called on startup in State 0; safely defaults to full capacity if missing.
        """
        try:
            with open(self.flashPath, "r") as f:
                data = json.load(f)
            self.remainingDoses = max(0, min(self.capacity, int(data.get("remainingDoses", self.capacity))))
            self.pendingRefill = bool(data.get("pendingRefill", False))
            Log.i(f"PillMeter loaded: remaining={self.remainingDoses}, pendingRefill={self.pendingRefill}")
        except Exception as e:
            Log.w(f"PillMeter flash not found/invalid ({e}); defaulting to full ({self.capacity})")
            self.remainingDoses = self.capacity
            self.pendingRefill = False

    def saveToFlash(self):
        """Write the current pill count and pending refill flag to pillmeter.json.

        Called whenever a dose is used or a caregiver clicks Refilled on the web page.
        """
        try:
            with open(self.flashPath, "w") as f:
                json.dump({
                    "remainingDoses": self.remainingDoses,
                    "pendingRefill": self.pendingRefill
                }, f)
        except Exception as e:
            Log.e(f"PillMeter save failed: {e}")

    def consumeDose(self):
        """Subtract 1 from remaining doses when a compartment was opened and save to flash.

        Called in State 5 (Taken) and State 6 (Confirm Missed), stopping cleanly at 0.
        """
        if self.remainingDoses > 0:
            self.remainingDoses -= 1
            self.saveToFlash()
            Log.i(f"PillMeter consumed 1 dose -> remaining={self.remainingDoses}")

    def stagePendingRefill(self):
        """Remember that the caregiver clicked Refilled until WaitNextDose applies it.

        Called by CloudSync when polling sees a newer refill count and saved to flash.
        """
        self.pendingRefill = True
        self.saveToFlash()
        Log.i("PillMeter staged pending refill")

    def applyPendingRefill(self):
        """Reset remaining doses back to full if a refill was staged from the web portal.

        Called on entering WaitNextDose (State 1) or receiving a refill mid-state.
        """
        if self.pendingRefill:
            self.remainingDoses = self.capacity
            self.pendingRefill = False
            self.saveToFlash()
            Log.i(f"PillMeter refill applied -> remaining={self.remainingDoses}")

    def hasPendingRefill(self):
        """Check whether a caregiver refill is waiting to be applied.

        Used after a dose finishes to decide between WaitNextDose and NoDosesLoaded.
        Returns True if a refill is staged, or False if not.
        """
        return self.pendingRefill

    def getLightLevel(self):
        """Decide how many LEDs on the 8-light strip should light up for the current supply.

        Called by MedicationController whenever the supply meter updates.
        Returns 8 for full (3) or empty (0), 5 for medium (2), or 2 for low (1).
        """
        if self.remainingDoses >= 3:
            return 8   # Full: all 8 green
        if self.remainingDoses == 2:
            return 5   # 2 doses: 5 yellow
        if self.remainingDoses == 1:
            return 2   # Last dose: 2 flashing red
        return 8       # Empty (0): full 8-LED strip flashing red

    def getMeterColor(self):
        """Pick the RGB color matching how many doses remain.

        Called alongside getLightLevel() to paint the 8-LED strip green, yellow, or red.
        Returns an RGB color tuple (green for 3+, yellow for 2, red for 1 or 0).
        """
        if self.remainingDoses >= 3:
            return COLOR_GREEN
        if self.remainingDoses == 2:
            return COLOR_YELLOW
        return COLOR_RED

    def isFlashing(self):
        """Check whether the light strip should blink to warn of low or empty supply.

        Checked every loop cycle by MedicationController.
        Returns True when 1 or 0 doses remain, or False otherwise.
        """
        return self.remainingDoses <= 1

    def isEmpty(self):
        """Check whether the pill box is completely out of loaded doses.

        Used by state guards to decide when to enter NoDosesLoaded (State 9).
        Returns True when 0 doses remain, or False otherwise.
        """
        return self.remainingDoses <= 0


if __name__ == "__main__":
    pm = PillMeter(capacity=3)
    assert pm.getMeterColor() == COLOR_GREEN and pm.getLightLevel() == 8 and not pm.isFlashing()
    pm.consumeDose()
    assert pm.remainingDoses == 2 and pm.getMeterColor() == COLOR_YELLOW and not pm.isFlashing()
    pm.consumeDose()
    assert pm.remainingDoses == 1 and pm.getMeterColor() == COLOR_RED and pm.isFlashing() and not pm.isEmpty()
    pm.consumeDose()
    assert pm.remainingDoses == 0 and pm.isEmpty() and pm.isFlashing() and pm.getLightLevel() == 8
    pm.stagePendingRefill()
    assert pm.hasPendingRefill()
    pm.applyPendingRefill()
    assert pm.remainingDoses == 3 and not pm.hasPendingRefill() and pm.getMeterColor() == COLOR_GREEN
    Log.i("PillMeter tests passed!")
