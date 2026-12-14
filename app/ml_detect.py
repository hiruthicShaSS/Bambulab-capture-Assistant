"""Failed-print detection with Obico's ML model (the open-source "Spaghetti Detective" server).

The model runs in its own container (ghcr.io/thespaghettidetective/obico-ml-api-cpu). It is
given the address of a picture and answers with boxes around anything that looks like a
failing print, each with a confidence. A picture's score is the sum of its confidences; a
clean print scores 0.

Two sources are checked:

* Phone photos, as each batch arrives (one photo per layer). On our own prints every clean
  photo scored exactly 0 (546 of 546), and a real spaghetti failure scored on most photos
  from the layer it started. Alert: at least PHONE_HITS of the last PHONE_WINDOW photos
  have a detection.
* Printer camera frames, every CAM_EVERY seconds while printing. That catches a failure
  between batch uploads. Alert: Obico's own rule, tuned on years of real prints at one
  snapshot every 10 s (ml_api/README.md, "What the scores mean, and when to alert").

Failure detection by Obico: https://github.com/TheSpaghettiDetective/obico-server/tree/release/ml_api
(AGPL-3.0; we run their published image unchanged).
"""
import logging
import secrets
import threading
import time
from pathlib import Path

import requests

log = logging.getLogger("ml")

# phone photos
PHONE_WARMUP = 5     # first photos of a print are not judged (purge line, empty bed)
PHONE_WINDOW = 5
PHONE_HITS = 3
# printer camera: Obico's numbers (FD_1ST_GEN_PARAMS)
CAM_EVERY = 10       # seconds between frames
CAM_WARMUP = 30      # snapshots ignored at the start of a print
EWM_ALPHA = 2 / 13   # span 12
THRESH_LOW = 0.38
THRESH_HIGH = 0.78
ROLLING_MEAN_SHORT = 310
SHORT_MULTIPLE = 3.8
LONG_WINDOW = 7200   # snapshots in the camera's long-run average
TOKEN_TTL = 120


class MLDetector:
    def __init__(self, api_url, image_base):
        self.api_url = api_url.rstrip("/")
        self.image_base = image_base.rstrip("/")  # how the ML container reaches this server
        self.session = requests.Session()
        self._images = {}  # token -> (bytes | Path, expires)
        self._lock = threading.Lock()
        self.last_error = None
        self.last_ok = None

    # ------------------------------------------------------------ image hand-off

    def _offer(self, data):
        token = secrets.token_urlsafe(16)
        now = time.time()
        with self._lock:
            for k in [k for k, (_, exp) in self._images.items() if exp < now]:
                del self._images[k]
            self._images[token] = (data, now + TOKEN_TTL)
        return token

    def take(self, token):
        """Bytes of an offered image (served at /api/ml/img/<token>), or None."""
        with self._lock:
            item = self._images.get(token)
        if not item or item[1] < time.time():
            return None
        data = item[0]
        return data.read_bytes() if isinstance(data, Path) else data

    def _forget(self, token):
        with self._lock:
            self._images.pop(token, None)

    # ------------------------------------------------------------ scoring

    def detect(self, data):
        """data: Path or JPEG bytes. Returns (score, detections) or (None, []) on error."""
        token = self._offer(data)
        try:
            r = self.session.get(f"{self.api_url}/p/",
                                 params={"img": f"{self.image_base}/api/ml/img/{token}"}, timeout=(3, 30))
            r.raise_for_status()
            dets = r.json().get("detections", [])
            self.last_ok, self.last_error = time.time(), None
            return float(sum(d[1] for d in dets)), dets
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:200]
            log.warning("ML detector: %s", self.last_error)
            return None, []
        finally:
            self._forget(token)

    def healthy(self):
        try:
            return self.session.get(f"{self.api_url}/hc/", timeout=3).text.strip() == "ok"
        except Exception:
            return False

    def status(self):
        return {"api": self.api_url, "last_ok": self.last_ok, "error": self.last_error}


def phone_verdict(scores):
    """scores: this print's phone-photo scores, oldest first. True = looks like a failure."""
    if len(scores) <= PHONE_WARMUP:
        return False
    recent = scores[PHONE_WARMUP:][-PHONE_WINDOW:]
    return sum(1 for s in recent if s > 0) >= PHONE_HITS


class CameraWatch:
    """Obico's rule on a stream of printer camera scores for one print."""

    def __init__(self, long_avg=0.0, long_n=0):
        self.n = 0
        self.ewm = 0.0
        self.recent = []
        self.long_avg = long_avg   # the camera's normal level, kept across prints
        self.long_n = long_n

    def add(self, score, sensitivity=1.0):
        """Returns (alert, adjusted smoothed score)."""
        score *= max(0.1, sensitivity)
        self.n += 1
        self.ewm = EWM_ALPHA * score + (1 - EWM_ALPHA) * self.ewm
        self.recent.append(score)
        del self.recent[:-ROLLING_MEAN_SHORT]
        self.long_n = min(self.long_n + 1, LONG_WINDOW)
        self.long_avg += (score - self.long_avg) / self.long_n
        if self.n <= CAM_WARMUP:
            return False, 0.0
        adjusted = self.ewm - self.long_avg
        if adjusted < THRESH_LOW:
            return False, adjusted
        if adjusted > THRESH_HIGH:
            return True, adjusted
        short = sum(self.recent) / len(self.recent) - self.long_avg
        return adjusted > SHORT_MULTIPLE * short, adjusted


def prepare_photo(path, size=1280):
    """Phone photo -> upright JPEG bytes, longest side `size` (the ML server ignores EXIF
    rotation; 1280 px gave the same verdicts as full size on our test prints)."""
    import io
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    im.thumbnail((size, size))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()
