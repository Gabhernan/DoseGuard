"""
# HttpClient.py
# Short-timeout HTTPS/HTTP wrapper with HTTP/1.1, User-Agent, chunked encoding,
# and Google Apps Script 302 redirect handling.
# Used by CloudSync and HeartbeatMonitor without modifying Net.py or calling Net._send().
"""

import gc
import json
import socket
import ssl
from Log import *
import config


class HttpClient:
    """Sends messages from the Pico over Wi-Fi to a web address and gets a reply back.

    Handles GET (asking for information), POST (sending information), headers (extra
    labels like data type), status codes (like 200 OK or 302 moved), and short timeouts
    if Wi-Fi is down so the Pico never freezes.
    """

    def __init__(self, timeout=None, feedWdt=None):
        """Set the maximum wait time and optional safety-timer reset helper.

        Called once when MedicationController builds the web client for CloudSync
        and HeartbeatMonitor.
        """
        self.timeout = timeout if timeout is not None else config.HTTP_TIMEOUT_SEC
        self.feedWdt = feedWdt

    def _petWdt(self):
        """Reset the Pico's safety watchdog timer so slow Wi-Fi won't reboot it.

        Called right before and after talking to a web server.
        """
        if self.feedWdt is not None:
            try:
                self.feedWdt()
            except Exception:
                pass

    def _parseUrl(self, url):
        """Split a web address into protocol, site name, port number, and page path.

        Used internally before opening a connection to Google or Healthchecks.io.
        Returns (proto, host, port, path) and raises ValueError if not http or https.
        """
        if url.startswith("https://"):
            proto, defaultPort, rest = "https", 443, url[8:]
        elif url.startswith("http://"):
            proto, defaultPort, rest = "http", 80, url[7:]
        else:
            raise ValueError("Unsupported URL scheme: " + str(url))

        slashIdx = rest.find("/")
        hostPort = rest[:slashIdx] if slashIdx >= 0 else rest
        path = rest[slashIdx:] if slashIdx >= 0 else "/"

        if ":" in hostPort:
            host, portStr = hostPort.split(":", 1)
            port = int(portStr)
        else:
            host, port = hostPort, defaultPort
        return proto, host, port, path

    def _writeAll(self, stream, dataBytes):
        """Push an entire request message out over Wi-Fi until every byte is sent.

        Called when sending headers or a JSON dose log to a server.
        Raises an OSError if Wi-Fi stops accepting data mid-send.
        """
        sent = 0
        total = len(dataBytes)
        while sent < total:
            n = stream.write(dataBytes[sent:])
            if not n:
                raise OSError("Socket write failed")
            sent += n

    def _readExact(self, stream, n):
        """Read a known number of bytes from the server's reply message.

        Used when response headers tell us the exact reply length up front.
        Returns the bytes received and raises an error if Wi-Fi fails.
        """
        chunks = []
        remaining = n
        while remaining > 0:
            piece = stream.read(remaining if remaining < 1024 else 1024)
            if not piece:
                break
            chunks.append(piece)
            remaining -= len(piece)
        return b"".join(chunks)

    def _readChunkedBody(self, stream):
        """Read a server reply sent in small labeled pieces instead of one block.

        Google servers often send long JSON replies in chunks when using HTTP/1.1.
        Returns all chunks combined as bytes and raises an error if Wi-Fi drops.
        """
        chunks = []
        while True:
            sizeLine = stream.readline()
            if not sizeLine:
                break
            sizeHex = sizeLine.split(b";", 1)[0].strip()
            if not sizeHex:
                continue
            chunkSize = int(sizeHex, 16)
            if chunkSize == 0:
                break
            chunks.append(self._readExact(stream, chunkSize))
            stream.readline()  # consume trailing CRLF after chunk
        return b"".join(chunks)

    def _readUntilClose(self, stream):
        """Read a server's reply piece by piece until the server hangs up.

        Used as a fallback when no length header or chunk format was sent.
        Returns the full reply as bytes and raises an error if Wi-Fi disconnects.
        """
        chunks = []
        while True:
            piece = stream.read(1024)
            if not piece:
                break
            chunks.append(piece)
        return b"".join(chunks)

    def _singleRequest(self, method, url, data=None, headers=None):
        """Send one GET or POST message with headers and read its status code and reply.

        GET asks for data, POST sends data, and headers carry labels like content type;
        returns (status_code, redirect_url, reply_text) and raises an error on timeout.
        """
        proto, host, port, path = self._parseUrl(url)
        sock = None
        stream = None
        try:
            self._petWdt()
            addr = socket.getaddrinfo(host, port)[0][-1]
            sock = socket.socket()
            sock.settimeout(self.timeout)
            sock.connect(addr)

            if proto == "https":
                try:
                    stream = ssl.wrap_socket(sock, server_hostname=host)
                except TypeError:
                    stream = ssl.wrap_socket(sock)
            else:
                stream = sock

            bodyBytes = b""
            if data is not None:
                bodyBytes = json.dumps(data).encode("utf-8")

            reqHeaders = {
                "Host": host,
                "User-Agent": "Mozilla/5.0 (PicoW MicroPython)",
                "Accept": "application/json, text/plain, */*",
                "Connection": "close",
            }
            if data is not None:
                reqHeaders["Content-Type"] = "application/json"
                reqHeaders["Content-Length"] = str(len(bodyBytes))
            if headers:
                for k in headers:
                    reqHeaders[k] = headers[k]

            lines = [f"{method} {path} HTTP/1.1"]
            for k, v in reqHeaders.items():
                lines.append(f"{k}: {v}")
            headBytes = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")

            self._writeAll(stream, headBytes)
            if bodyBytes:
                self._writeAll(stream, bodyBytes)

            statusLine = stream.readline()
            if not statusLine:
                raise OSError("Empty HTTP status line")
            parts = statusLine.split(None, 2)
            status = int(parts[1]) if len(parts) >= 2 else 0

            location = None
            isChunked = False
            contentLength = None
            while True:
                line = stream.readline()
                if not line or line == b"\r\n":
                    break
                lower = line.lower()
                if lower.startswith(b"location:"):
                    location = line.split(b":", 1)[1].decode("utf-8").strip()
                elif lower.startswith(b"transfer-encoding:") and b"chunked" in lower:
                    isChunked = True
                elif lower.startswith(b"content-length:"):
                    try:
                        contentLength = int(line.split(b":", 1)[1].decode("utf-8").strip())
                    except Exception:
                        pass

            # Only read body if not redirecting (keeps 302 follow-up fast and saves RAM)
            text = ""
            if status not in (301, 302, 303, 307, 308):
                if isChunked:
                    rawBody = self._readChunkedBody(stream)
                elif contentLength is not None:
                    rawBody = self._readExact(stream, contentLength)
                else:
                    rawBody = self._readUntilClose(stream)
                text = rawBody.decode("utf-8", "ignore")

            self._petWdt()
            return status, location, text
        finally:
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
            if sock is not None and sock is not stream:
                try:
                    sock.close()
                except Exception:
                    pass

    def _parseResponse(self, status, text, url):
        """Turn the server's raw reply text and status code into a Python dictionary.

        Flags HTML error pages (like 404 Not Found) and accepts plain-text "OK" replies.
        Returns a dictionary with the server's reply or an error note.
        """
        if not text:
            return {"ok": 200 <= status < 300, "status": status}
        try:
            return json.loads(text)
        except Exception:
            stripped = text.lstrip()
            if stripped.startswith("<"):
                return {
                    "error": "HTML response instead of JSON (check Deployment A 'Anyone' /exec URL)",
                    "status": status,
                    "url": url[:80],
                    "preview": stripped[:100],
                }
            # Services like Healthchecks.io return plain text ("OK")
            return {"ok": 200 <= status < 300, "status": status, "text": text}

    def _requestWithRedirects(self, method, url, data=None, headers=None, maxRedirects=3):
        """Send a request and follow Google's 302 redirect replies automatically.

        Google Apps Script runs our script and replies with status code 302 pointing to a
        result address fetched via GET. Returns the final reply dictionary and raises on timeout.
        """
        curMethod = method
        curUrl = url
        curData = data
        curHeaders = headers
        redirects = 0

        while True:
            gc.collect()
            status, location, text = self._singleRequest(curMethod, curUrl, curData, curHeaders)
            if status in (301, 302, 303, 307, 308) and location and redirects < maxRedirects:
                if location.startswith("/"):
                    proto, host, port, _ = self._parseUrl(curUrl)
                    defaultPort = 443 if proto == "https" else 80
                    hostPart = host if port == defaultPort else f"{host}:{port}"
                    location = f"{proto}://{hostPart}{location}"
                redirects += 1
                curMethod = "GET"
                curUrl = location
                curData = None
                curHeaders = None
                continue
            return self._parseResponse(status, text, curUrl)

    def get(self, url, headers=None):
        """Ask a web address for information (GET) and follow any redirects.

        Used by CloudSync to pull the schedule and HeartbeatMonitor for pings; times out
        quickly if Wi-Fi is down. Returns the reply dictionary, or None if it fails.
        """
        try:
            return self._requestWithRedirects("GET", url, data=None, headers=headers)
        except Exception as e:
            Log.e(f"HttpClient GET error: {e}")
            return None

    def post(self, url, data, headers=None):
        """Send information from the Pico to a web address (POST) and read the reply.

        Used by CloudSync to tell Apps Script a pill was taken, missed, or alerted so it can
        email the caregiver. Returns the reply dictionary, or None if Wi-Fi is down or times out.
        """
        try:
            return self._requestWithRedirects("POST", url, data=data, headers=headers)
        except Exception as e:
            Log.e(f"HttpClient POST error: {e}")
            return None


if __name__ == "__main__":
    # Early hardware test for Wi-Fi, NTP, and GET/POST to Apps Script
    from Net import Net
    net = Net()
    net.connect(config.WIFI_SSID, config.WIFI_PASSWORD)
    net.updateTime(config.NTP_STD_OFFSET)
    client = HttpClient(timeout=config.HTTP_TIMEOUT_SEC)

    pollUrl = f"{config.APPS_SCRIPT_URL}?action=poll&token={config.API_TOKEN}&deviceId={config.DEVICE_ID}"
    Log.i("Testing GET to Apps Script...")
    print("GET result:", client.get(pollUrl))

    Log.i("Testing POST to Apps Script...")
    testPayload = {
        "token": config.API_TOKEN,
        "deviceId": config.DEVICE_ID,
        "action": "event",
        "eventType": "test_ping",
        "medNames": "TestMed",
        "status": "test"
    }
    print("POST result:", client.post(config.APPS_SCRIPT_URL, testPayload))
