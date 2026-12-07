"""
# main.py
# Main startup script that runs automatically when the Pico W powers on.
# Creates the MedicationController and keeps the device running until stopped.
"""

from Log import *
from Lights import BLACK
from MedicationController import MedicationController


def main():
    """Start the pill tracker and shut down lights and sounds if stopped.

    Runs automatically when the Pico boots up. Stops outputs cleanly on Ctrl+C,
    and silences the buzzer before re-raising any unexpected error.
    """
    Log.i("Starting Smart Medication Dose Tracker...")
    controller = MedicationController()
    try:
        controller.run()
    except KeyboardInterrupt:
        Log.i("Stopped by user (KeyboardInterrupt)")
        controller.buzzer.stop()
        controller.greenLed.off()
        controller.yellowLed.off()
        controller.redLed.off()
        controller.lightStrip.setColor(BLACK, 0)
    except Exception as e:
        Log.e(f"Fatal error in main loop: {e}")
        controller.buzzer.stop()
        raise


if __name__ == "__main__":
    main()
