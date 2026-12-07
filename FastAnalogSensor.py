"""
# FastAnalogSensor.py
# Non-blocking AnalogSensor subclass for the 3 compartment LDRs.
# Reads rawValue() once per loop with zero sleep, avoiding AnalogSensor.tripped()'s 0.2s delay.
"""

from Sensors import AnalogSensor
from Log import *


class FastAnalogSensor(AnalogSensor):
    """Reads a box light sensor quickly without pausing the rest of the Pico.

    Keeps the last three light readings in memory so one noisy flash does not
    trick the device into thinking a compartment lid opened.
    """

    def __init__(self, pin, name="FastAnalogSensor", lowActive=True, threshold=30000):
        """Set up one compartment light sensor and its three-reading memory list.

        Called once when MedicationController starts up for boxes 1, 2, and 3
        using the pin number and darkness cutoff from config.py.
        """
        super().__init__(pin, name, lowActive, threshold)
        self.samples = []
        self.sampleIndex = 0

    def tripped(self):
        """Check whether this compartment lid is open right now.

        Takes one quick reading per loop cycle and averages the last three readings
        instead of pausing the Pico with sleep(). Returns True if open, or False if closed.
        """
        val = self.rawValue()
        if len(self.samples) < 3:
            self.samples.append(val)
        else:
            self.samples[self.sampleIndex] = val
            self.sampleIndex = (self.sampleIndex + 1) % 3

        avg = sum(self.samples) / len(self.samples)
        if (self._lowActive and avg < self._threshold) or (not self._lowActive and avg > self._threshold):
            return True
        return False


if __name__ == "__main__":
    import time
    import config

    ldr1 = FastAnalogSensor(config.LDR1_PIN, "ldr1", config.LDR_LOW_ACTIVE, config.LDR1_THRESHOLD)
    ldr2 = FastAnalogSensor(config.LDR2_PIN, "ldr2", config.LDR_LOW_ACTIVE, config.LDR2_THRESHOLD)
    ldr3 = FastAnalogSensor(config.LDR3_PIN, "ldr3", config.LDR_LOW_ACTIVE, config.LDR3_THRESHOLD)

    Log.i("Reading 3 FastAnalogSensors (Ctrl+C to stop)...")
    while True:
        print(
            f"C1:{ldr1.rawValue()}({ldr1.tripped()}) | "
            f"C2:{ldr2.rawValue()}({ldr2.tripped()}) | "
            f"C3:{ldr3.rawValue()}({ldr3.tripped()})"
        )
        time.sleep(0.3)
