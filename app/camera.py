"""Live view from the printer's own camera (Bambu A1 / A1 mini / P1: JPEG frames over TLS on port 6000).

The printer sends a frame every couple of seconds. We only stay connected while someone is
looking (any request for a frame), and disconnect IDLE_AFTER seconds after the last one.
"""
import logging
import socket
import ssl
import struct
import threading
import time

log = logging.getLogger("camera")

PORT = 6000
IDLE_AFTER = 30      # seconds without a viewer before we disconnect
RETRY_AFTER = 5      # seconds between reconnects after an error


class PrinterCamera:
    def __init__(self, ip, access_code, ip_resolver=None):
        self.ip = ip
        self.ip_resolver = ip_resolver
        self.access_code = access_code
        self.frame = None          # latest JPEG bytes
        self.frame_at = 0.0
        self.seq = 0               # frame counter, so viewers can ask for "newer than N"
        self.error = None
        self.last_wanted = 0.0
        self.cond = threading.Condition()
        self.thread = None

    # ---------------------------------------------------------------- public

    def latest(self, after=0, wait=8.0):
        """Newest frame as (jpeg bytes, frame number, time taken). Starts the reader if needed
        and waits up to `wait` seconds for a frame numbered above `after`. (None, 0, 0) if none."""
        with self.cond:
            self.last_wanted = time.time()
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._run, daemon=True, name="camera")
                self.thread.start()
            self.cond.wait_for(lambda: self.seq > after, timeout=wait)
            return self.frame, self.seq, self.frame_at

    def status(self):
        return {"connected": self.thread is not None and self.thread.is_alive() and self.error is None,
                "frame_at": self.frame_at or None, "error": self.error}

    # ---------------------------------------------------------------- reader

    def _auth_packet(self):
        return (struct.pack("<IIII", 0x40, 0x3000, 0, 0)
                + b"bblp".ljust(32, b"\0") + self.access_code.encode().ljust(32, b"\0"))

    def _idle(self):
        return time.time() - self.last_wanted > IDLE_AFTER

    def _resolve_ip(self, force=False):
        if self.ip_resolver is not None:
            resolved = self.ip_resolver.resolve(force=force)
            if resolved:
                self.ip = resolved
        return self.ip

    def _run(self):
        force_resolve = False
        log.info("Camera: viewer connected, starting stream reader")
        while not self._idle():
            try:
                ip = self._resolve_ip(force=force_resolve)
                force_resolve = False
                if not ip:
                    raise ConnectionError("printer IP not available from Home Assistant")
                self._read_frames(ip)
            except Exception as exc:  # network trouble, printer off, wrong code...
                force_resolve = True
                with self.cond:
                    self.error = f"{type(exc).__name__}: {exc}"
                log.warning("Camera: %s", self.error)
                deadline = time.time() + RETRY_AFTER
                while time.time() < deadline and not self._idle():
                    time.sleep(0.5)
        log.info("Camera: no viewers for %ss, disconnected", IDLE_AFTER)

    def _read_frames(self, ip):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # the printer uses a self-signed certificate
        log.info("Camera: connecting to %s:%s", ip, PORT)
        with socket.create_connection((ip, PORT), timeout=15) as raw, \
                ctx.wrap_socket(raw, server_hostname=ip) as s:
            s.sendall(self._auth_packet())
            while not self._idle():
                header = _recv(s, 16)
                size = struct.unpack("<I", header[:4])[0]
                if not 0 < size < 10_000_000:
                    raise ValueError(f"bad frame size {size}")
                jpg = _recv(s, size)
                if jpg[:2] != b"\xff\xd8":
                    raise ValueError("frame is not a JPEG")
                with self.cond:
                    self.frame, self.frame_at, self.error = jpg, time.time(), None
                    self.seq += 1
                    self.cond.notify_all()


def _recv(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("printer closed the camera connection")
        buf += chunk
    return bytes(buf)
