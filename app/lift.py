"""Corner-lift (warping) check on the phone photos. Experimental: it only warns.

How it works, per photo, with no alignment between photos (the A1 bed moves, so every
photo shows the print somewhere else):
  1. Find the build plate: the largest region of the plate's colour (sampled from the
     lower middle of the photo), and its outline.
  2. The print is what sits on the plate but is not plate-coloured, and has plate right
     below its bottom edge (that rules out the toolhead, the gantry and things behind).
  3. Trace the print's bottom edge (lowest print pixel in every column) and fit a straight
     line through its middle 60 %. A corner that lifts off the plate bends the ends of that
     edge upwards, away from the line. Perspective keeps straight edges straight, so the
     bed's position does not matter.
Over the print, each end is compared with its own reading from the first layers, and a
warning needs most of the recent photos to agree.

Limits: it needs a part with a long straight front edge (the parts that warp most), a print
that stands out from the plate in colour, and a camera that sees the front edge. Round or
organic parts, white on the gold plate, or dark on the dark plate are skipped
("not measurable"). From a front, elevated phone view a 1-2 mm lift is only a few pixels,
which is why it warns rather than pausing.
"""
import cv2
import numpy as np

WIDTH = 900            # analysis width in px
MAX_RESID = 1.5        # px: the bottom edge must be this straight in the middle
MIN_PART = 200         # px: part must be at least this wide in the photo
MAX_CURL = 0.06        # an end this far off the line (share of the width) is the wrong outline, not a lift
MIN_ONPLATE = 0.75
BASE_N = 5             # readings that make the baseline
WINDOW, NEED = 6, 4    # warn when NEED of the last WINDOW readings show the lift
CLEAR_AT = 1           # clear when at most this many of the last WINDOW do


def load(path, width=WIDTH):
    im = cv2.imread(str(path), cv2.IMREAD_REDUCED_COLOR_2)  # applies EXIF rotation; 2x faster
    if im is not None and im.shape[1] < width:
        im = cv2.imread(str(path))
    if im is None:
        return None
    return cv2.resize(im, (width, int(im.shape[0] * width / im.shape[1])), interpolation=cv2.INTER_AREA)


def measure(im):
    """Bottom-edge curl of the print in one photo, or None when it cannot be measured.
    Returns dict(L, R: px the left/right end sits above the fitted line; width: part width
    in px; resid: straightness of the middle; onplate: share of the edge resting on plate)."""
    if im is None:
        return None
    h, w = im.shape[:2]
    lab = cv2.cvtColor(cv2.GaussianBlur(im, (5, 5), 0), cv2.COLOR_BGR2LAB).astype(np.float32)
    band = lab[int(.6 * h):int(.85 * h), int(.3 * w):int(.7 * w)].reshape(-1, 3)
    bed = np.median(band, 0)
    d = np.sqrt((((lab - bed) * [0.5, 1, 1]) ** 2).sum(2))
    platem = cv2.morphologyEx((d < 14).astype(np.uint8) * 255, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, labs, st, _ = cv2.connectedComponentsWithStats(platem)
    if n < 2:
        return None
    plate = (labs == 1 + np.argmax(st[1:, 4])).astype(np.uint8) * 255
    cnt, _ = cv2.findContours(plate, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    hull = np.zeros_like(plate)
    cv2.drawContours(hull, [cv2.convexHull(max(cnt, key=cv2.contourArea))], -1, 255, -1)
    obj = ((hull > 0) & (plate == 0) & (d > 28)).astype(np.uint8) * 255
    obj = cv2.morphologyEx(obj, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, labs, st, _ = cv2.connectedComponentsWithStats(obj)
    best = None
    for k in range(1, n):
        x, y, ww, hh, a = st[k]
        if a < 800 or ww < 40:
            continue
        o = labs[y:y + hh, x:x + ww] == k
        low = y + hh - 1 - np.argmax(o[::-1], axis=0)        # lowest pixel per column
        cols = np.arange(x, x + ww)
        below = np.array([plate[min(h - 1, l + 4):min(h, l + 12), c].mean() / 255 for c, l in zip(cols, low)])
        ok = float(np.mean(below > 0.6))
        if ok < 0.7:
            continue
        if best is None or a > best[0]:
            best = (a, cols, low.astype(float), ok)
    if best is None:
        return None
    _, cols, low, ok = best
    m0, m1 = int(len(cols) * .2), int(len(cols) * .8)
    if m1 - m0 < 10:
        return None
    coef = np.polyfit(cols[m0:m1], low[m0:m1], 1)
    dev = np.polyval(coef, cols) - low                         # > 0: edge above the line
    e = max(3, int(len(cols) * .06))
    return {"L": round(float(np.median(dev[:e])), 1), "R": round(float(np.median(dev[-e:])), 1),
            "width": int(len(cols)), "resid": round(float(np.median(np.abs(dev[m0:m1]))), 2),
            "onplate": round(ok, 2)}


def usable(r):
    return bool(r and r["resid"] <= MAX_RESID and r["width"] >= MIN_PART and r["onplate"] >= MIN_ONPLATE
                and max(abs(r["L"]), abs(r["R"])) <= MAX_CURL * r["width"])


class LiftWatch:
    """Per print: keeps the readings, the first-layers baseline and the verdict."""

    def __init__(self):
        self.readings = []      # usable readings, in order
        self.base = None        # {"L", "R", "width"}
        self.hits = []          # per reading: "L", "R" or None
        self.state = "learning"  # learning | watching | lifting | not measurable
        self.seen = 0
        self.count = 0          # usable readings so far (self.readings keeps only the latest)
        self.side = None

    KEEP = 20  # readings and hits kept (more than WINDOW and BASE_N need)

    def to_dict(self):
        """State to store with the job, so a server restart keeps the first-layers baseline."""
        return {"readings": self.readings[-self.KEEP:], "base": self.base, "hits": self.hits[-self.KEEP:],
                "state": self.state, "seen": self.seen, "count": self.count, "side": self.side}

    @classmethod
    def from_dict(cls, d):
        w = cls()
        if isinstance(d, dict):
            w.readings = list(d.get("readings") or [])
            w.base = d.get("base")
            w.hits = list(d.get("hits") or [])
            w.state = d.get("state") or "learning"
            w.seen = int(d.get("seen") or 0)
            w.count = int(d.get("count") or len(w.readings))
            w.side = d.get("side")
        return w

    def add(self, r, layer=None):
        """Feed one photo's measure(); returns (changed_to_lifting, cleared, info)."""
        self.seen += 1
        if not usable(r):
            if self.base is None and self.seen >= 25 and len(self.readings) < 3:
                self.state = "not measurable"
            return False, False, self.info()
        if self.base is not None and not (0.65 < r["width"] / self.base["width"] < 1.5):
            return False, False, self.info()  # a different outline was picked: skip it
        self.readings.append({**r, "layer": layer})
        self.count += 1
        del self.readings[:-self.KEEP]
        del self.hits[:-self.KEEP]
        if self.base is None:
            if len(self.readings) >= BASE_N:
                first = self.readings[:BASE_N]
                self.base = {k: float(np.median([x[k] for x in first])) for k in ("L", "R", "width")}
                self.state = "watching"
            return False, False, self.info()
        thr = max(2.0, 0.004 * r["width"])
        dl, dr = r["L"] - self.base["L"], r["R"] - self.base["R"]
        self.hits.append("L" if dl >= thr and dl >= dr else "R" if dr >= thr else None)
        recent = self.hits[-WINDOW:]
        worst = max(("L", "R"), key=recent.count)
        was = self.state == "lifting"
        if not was and len(recent) >= WINDOW and recent.count(worst) >= NEED:
            self.state, self.side = "lifting", worst
            return True, False, self.info()
        if was and sum(1 for x in recent if x) <= CLEAR_AT:
            self.state = "watching"
            return False, True, self.info()
        return False, False, self.info()

    def info(self):
        last = self.readings[-1] if self.readings else None
        out = {"state": self.state, "readings": self.count}
        if self.base and last:
            out["left_px"] = round(last["L"] - self.base["L"], 1)
            out["right_px"] = round(last["R"] - self.base["R"], 1)
        if self.state == "lifting":
            out["side"] = "left" if self.side == "L" else "right"
            recent = self.readings[-WINDOW:]
            out["peak_px"] = round(max(x[self.side] for x in recent) - self.base[self.side], 1)
        return out
