"""
# HeartbeatMonitor.py
# Sends periodic Healthchecks.io HTTP GET pings every 15 minutes (shortened in DEMO_MODE)
# outside StateModel, polled via check() inside MedicationController.stateDo().
"""

from Counters import SoftwareTimer
from Log import *
from HttpClient import HttpClient
import config


class HeartbeatMonitor:
    """Sends regular "I am still online" pings to Healthchecks.io on a timer.

    If the Pico loses power or Wi-Fi for too long, Healthchecks.io notices the missing
    pings and alerts the caregiver.
    """

    def __init__(self, net, pingUrl=None, intervalSeconds=None, httpClient=None):
        """Set up the Healthchecks.io web address, repeat interval, and ping timer.

        Called once when MedicationController starts up.
        """
        self.net = net
        self.pingUrl = pingUrl if pingUrl is not None else config.HEALTHCHECKS_URL
        self.intervalSeconds = (
            intervalSeconds if intervalSeconds is not None else config.HEARTBEAT_INTERVAL_SEC
        )
        self.httpClient = httpClient if httpClient is not None else HttpClient(config.HTTP_TIMEOUT_SEC)
        self.timeSynced = False
        self.heartbeattimer = SoftwareTimer("heartbeattimer", self)

    def setTimeSynced(self, synced):
        """Tell HeartbeatMonitor the Pico is online and send the first ping in 2 seconds.

        Called once in State 0 after Wi-Fi connects and NTP sets the clock.
        """
        wasSynced = self.timeSynced
        self.timeSynced = bool(synced)
        if self.timeSynced and not wasSynced:
            # Send initial boot ping shortly after sync (2s), then repeat on intervalSeconds
            self.heartbeattimer.start(2)

    def check(self):
        """Check heartbeattimer inside stateDo() to see if it is time to ping Healthchecks.io."""
        self.heartbeattimer.check()

    def checkIfTimeSynced(self):
        """Check the heartbeat timer during State 0 only after startup sync finishes."""
        if self.timeSynced:
            self.check()

    def timeout(self, name):
        """Send a GET ping to Healthchecks.io when the timer rings, then restart the timer.

        If Wi-Fi is down or the server doesn't reply, logs a warning and tries again next cycle.
        """
        if name != "heartbeattimer":
            return
        try:
            if self.net and self.net.isConnected():
                res = self.httpClient.get(self.pingUrl)
                if res:
                    Log.i("HeartbeatMonitor: Healthchecks.io ping OK")
                else:
                    Log.w("HeartbeatMonitor: Healthchecks.io ping failed")
            else:
                Log.w("HeartbeatMonitor: skipped ping (Wi-Fi disconnected)")
        finally:
            self.heartbeattimer.start(self.intervalSeconds)


if __name__ == "__main__":
    import time
    from Net import Net

    net = Net()
    net.connect(config.WIFI_SSID, config.WIFI_PASSWORD)
    hb = HeartbeatMonitor(net, config.HEALTHCHECKS_URL, intervalSeconds=10)
    hb.setTimeSynced(True)
    Log.i("Testing HeartbeatMonitor (waiting 12s for 2 pings)...")
    start = time.time()
    while time.time() - start < 12:
        hb.check()
        time.sleep(0.2)
