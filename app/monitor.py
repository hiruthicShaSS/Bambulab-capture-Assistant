"""Failed-print (spaghetti) detection from the uploaded photos.

Every photo is aligned to the bed (same homography method as the renderer), so the
print and the bed stand still and only the toolhead, gantry and failures change.

For each new photo:
  reference = per-pixel median of older aligned photos (layers i-8 .. i-5)
  change    = pixels that differ from the reference in ALL of the last 3 photos
The toolhead is in a different place in each photo, so the "all 3" rule ignores it.
A normal print adds a thin sliver per layer. Spaghetti, a detached part or a blob adds a
lot of lasting change at once. That fraction of the bed area is the score. An alert
fires when it is well above this print's own normal level for 3 photos in a row.
"""
import logging
import threading
import time
from collections import deque
from pathlib import Path

import cv2
import numpy as np

from . import timelapse as tl

log = logging.getLogger("monitor")

HISTORY = 9  # aligned frames kept per job
WARMUP = 12  # photos before alerts are allowed
DIFF_THRESHOLD = 28  # grey levels (after contrast normalisation)
STABLE_SPREAD = 22  # max grey-level spread across the reference photos for a pixel to count
SCENE_CHANGE = 0.6  # more than this changed at once = camera moved, not a failure


class JobMonitor:
    def __init__(self, roi):
        self.aligner = tl.Aligner("bed", roi)
        self.roi = roi
        self.ref_feat = None
        self.ref_shape = None
        self.roi_mask = None
        self.frames = deque(maxlen=HISTORY)
        self.last_feat = None
        self.last_H = None
        self.scores = []
        self.streak = 0
        self.seen = 0
        self.prev_view = None
        self.fails = 0
        self.stable = None
        self.since_stable = 0
        self.view_sift = cv2.SIFT_create(nfeatures=1500)
        self.view_matcher = cv2.BFMatcher()

    def _camera_moved(self, path):
        """Same test the renderer uses to split segments: did the phone move since the last photo?"""
        g = cv2.imread(str(path), cv2.IMREAD_REDUCED_GRAYSCALE_8)
        if g is None:
            return False
        cur = self.view_sift.detectAndCompute(g, None), g.shape[1]
        prev, self.prev_view = self.prev_view, cur
        if prev is None:
            return False
        (ka, da), width = cur
        kb, db = prev[0]
        if da is None or db is None or len(ka) < 10 or len(kb) < 10:
            return True
        good = [m for m, n in (p for p in self.view_matcher.knnMatch(da, db, k=2) if len(p) == 2)
                if m.distance < 0.75 * n.distance]
        if len(good) < 20:
            return True
        pa = np.float32([ka[m.queryIdx].pt for m in good])
        pb = np.float32([kb[m.trainIdx].pt for m in good])
        # an untouched camera keeps plenty of background features exactly in place
        if (np.linalg.norm(pa - pb, axis=1) < 0.01 * width).sum() >= 15:
            return False
        # close-ups are mostly moving bed: accept a small overall shift/zoom too
        A, inl = cv2.estimateAffinePartial2D(pa, pb, method=cv2.RANSAC, ransacReprojThreshold=3.0)
        if A is None or inl.sum() < 20:
            return True
        scale = np.sqrt(abs(np.linalg.det(A[:, :2])))
        shift = np.hypot(A[0, 2], A[1, 2]) / width
        return not (0.85 < scale < 1.18 and shift < 0.12)

    def _prep(self, gray):
        return cv2.GaussianBlur(cv2.createCLAHE(2.0, (8, 8)).apply(gray), (5, 5), 0)

    def add(self, path: Path, inject=None):
        """Returns the score for this photo (None while warming up / unalignable)."""
        gray, _, _ = tl.load_small_gray(path)
        if gray is None:
            return None
        self.seen += 1
        if self._camera_moved(path) and self.ref_feat is not None:
            log.info("monitor: camera moved at %s, starting over", path.name)
            self.ref_feat = None
            self.frames.clear()
            self.streak = 0
            self.stable = None
        if self.ref_feat is None:
            self.ref_shape = gray.shape
            self.roi_mask = self.aligner.mask_for(gray)
            self.ref_feat = self.aligner.features(gray, self.roi_mask)
            self.last_feat, self.last_H = self.ref_feat, np.eye(3)
            self.frames.append(self._prep(gray))
            return None
        mask = None
        if self.last_H is not None:
            inv = np.linalg.inv(self.last_H)
            mask = cv2.warpPerspective(self.roi_mask, inv, (gray.shape[1], gray.shape[0]))
            mask = cv2.dilate(mask, np.ones((31, 31), np.uint8))
        feat = self.aligner.features(gray, mask)
        H, n = self.aligner.match(feat, self.ref_feat)
        if H is None and self.last_feat is not None:
            H2, n2 = self.aligner.match(feat, self.last_feat)
            if H2 is not None:
                H = self.last_H @ H2
        if H is None:
            # blurred (bed moving) or blocked: skip it. Several in a row = new view.
            self.fails += 1
            if self.fails >= 3:
                log.info("monitor: %d photos could not be aligned, starting over at %s", self.fails, path.name)
                self.ref_feat = None
                self.frames.clear()
                self.streak = 0
                self.fails = 0
                self.stable = None
            return None
        self.fails = 0
        self.last_feat, self.last_H = feat, H
        h, w = self.ref_shape
        warped = cv2.warpPerspective(self._prep(gray), H, (w, h))
        if inject:
            inject(warped, self.seen)  # testing hook: draws fake failures in bed coordinates
        self.frames.append(warped)
        if len(self.frames) < HISTORY:
            return None
        fr = list(self.frames)
        old = np.stack(fr[:4])
        ref = np.median(old, axis=0).astype(np.uint8)
        # Only judge pixels that held still in the older photos: the bed plate and the
        # print. Background, gantry and toolhead move relative to the bed and drop out.
        # The steady-bed mask is learnt once and refreshed only while all looks normal,
        # so a growing failure cannot hide by making its own area "unsteady".
        self.since_stable += 1
        if self.stable is None or (self.since_stable >= 30 and self.streak == 0
                                   and (not self.scores or self.scores[-1] < 0.02)):
            spread = old.max(axis=0).astype(np.int16) - old.min(axis=0)
            self.stable = cv2.erode((spread < STABLE_SPREAD).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
            self.since_stable = 0
        stable = self.stable
        valid = (np.stack(fr) > 0).all(axis=0) & (self.roi_mask > 0) & stable
        if valid.sum() < 0.05 * (self.roi_mask > 0).sum():
            return None  # too little steady bed visible to judge
        diffs = [cv2.absdiff(f, ref) for f in fr[-3:]]
        lasting = np.minimum(np.minimum(diffs[0], diffs[1]), diffs[2])
        changed = ((lasting > DIFF_THRESHOLD) & valid).astype(np.uint8)
        changed = cv2.morphologyEx(changed, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        score = float(changed.sum() / valid.sum())
        if score > SCENE_CHANGE:
            # most of the bed changed at once: the phone was moved or the light changed
            log.info("monitor: scene changed at %s (%.2f), resetting", path.name, score)
            for _ in range(len(self.frames) - 1):
                self.frames.popleft()
            self.stable = None
            return None
        self.scores.append(score)
        return score

    def verdict(self, score, sensitivity=1.0):
        """True when this score (and the one before) look like a failure."""
        if score is None or self.seen < WARMUP or len(self.scores) < 4:
            self.streak = 0
            return False
        normal = float(np.median(self.scores[:-1]))
        limit = max(0.035, normal * 5) / max(0.1, sensitivity)
        self.streak = self.streak + 1 if score > limit else 0
        return self.streak >= 3


class FailureMonitor:
    """Runs JobMonitors in a background thread as photos arrive."""

    def __init__(self, tracker):
        self.tracker = tracker
        self.jobs: dict[str, JobMonitor] = {}
        self.queue = deque()
        self.wake = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="monitor").start()

    def reset_streak(self, job_id):
        mon = self.jobs.get(job_id)
        if mon:
            mon.streak = 0

    def submit(self, job_id, paths):
        for p in sorted(paths, key=lambda p: p.name):
            self.queue.append((job_id, p))
        self.wake.set()

    def _run(self):
        while True:
            self.wake.wait(5)
            self.wake.clear()
            while self.queue:
                job_id, path = self.queue.popleft()
                try:
                    self._check(job_id, path)
                except Exception:
                    log.exception("monitor failed on %s", path)

    def _check(self, job_id, path):
        t = self.tracker
        if not t.settings["failure_detection"]:
            return
        job = t.jobs.get(job_id)
        if not job or not path.exists():
            return
        mon = self.jobs.get(job_id)
        if mon is None:
            roi = [float(v) for v in t.settings["render_roi"].split(",")]
            mon = self.jobs[job_id] = JobMonitor(roi)
        score = mon.add(path)
        alert = mon.verdict(score, t.settings["failure_sensitivity"])
        with t.lock:
            f = job.setdefault("failure", {"scores": [], "alert": None})
            if score is not None:
                layer = job["files"].get(path.name, {}).get("layer")
                f["scores"].append([layer, round(score, 4)])
                del f["scores"][:-400]
            t._mark(job)
        if alert and not job["failure"].get("alert") and job["status"] not in ("finished", "failed", "cancelled", "stopped"):
            t.on_failure_suspected(job, path.name, score)
