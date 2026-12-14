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


ENDED = ("finished", "failed", "cancelled", "stopped")


class FailureMonitor:
    """Checks photos in a background thread as they arrive.

    With `ml` (an ml_detect.MLDetector) the ML model judges each phone photo, and with
    `camera` too it also watches the printer camera between batches. Without `ml` the
    older pixel-change JobMonitor above is used."""

    def __init__(self, tracker, ml=None, camera=None):
        self.tracker = tracker
        self.ml = ml
        self.camera = camera
        self.jobs: dict[str, JobMonitor] = {}
        self.ml_scores: dict[str, list] = {}   # job id -> phone photo scores
        self.cam_watch: dict[str, object] = {}  # job id -> ml_detect.CameraWatch
        self.cam_long = (0.0, 0)                # camera's normal level, carried across prints
        self.lift: dict[str, object] = {}       # job id -> lift.LiftWatch (corner lifting)
        self.queue = deque()
        self.wake = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="monitor").start()
        if ml is not None and camera is not None:
            threading.Thread(target=self._camera_loop, daemon=True, name="monitor-cam").start()

    def reset_streak(self, job_id):
        mon = self.jobs.get(job_id)
        if mon:
            mon.streak = 0
        if job_id in self.ml_scores:
            self.ml_scores[job_id] = [0.0] * len(self.ml_scores[job_id])
        w = self.cam_watch.get(job_id)
        if w is not None:
            w.ewm, w.recent = 0.0, []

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

    def _record(self, job, layer, score):
        t = self.tracker
        with t.lock:
            f = job.setdefault("failure", {"scores": [], "alert": None})
            f["scores"].append([layer, round(score, 4)])
            del f["scores"][:-400]
            t._mark(job)

    def _check_lift(self, job, path, layer):
        """Corner lifting (warping) on the phone photo: warns, never pauses."""
        from . import lift
        t = self.tracker
        w = self.lift.get(job["id"])
        if w is None:  # first photo since the server started: carry on from the stored state
            w = self.lift[job["id"]] = lift.LiftWatch.from_dict(job.get("lift_state"))
        up, cleared, info = w.add(lift.measure(lift.load(path)), layer)
        with t.lock:
            job["lift"] = info
            job["lift_state"] = w.to_dict()
            t._mark(job)
        if up:
            side = info.get("side", "a")
            if t.set_issue(job, "corner_lift", True, "warning", f"Corner may be lifting ({side} side)",
                           f"the print's bottom edge curls up at the {side} end (photo {path.name}); "
                           "check that the part is still stuck to the plate"):
                threading.Thread(target=t.phone.alert, daemon=True, args=(
                    job["id"], f"A corner may be lifting off the plate ({side}): {job['name']}")).start()
        elif cleared:
            t.set_issue(job, "corner_lift", False)

    def _check(self, job_id, path):
        t = self.tracker
        if not t.settings["failure_detection"]:
            return
        job = t.jobs.get(job_id)
        if not job or not path.exists():
            return
        layer = job["files"].get(path.name, {}).get("layer")
        try:
            self._check_lift(job, path, layer)
        except Exception:
            log.exception("lift check failed on %s", path)
        if self.ml is not None:
            from . import ml_detect
            score, dets = self.ml.detect(ml_detect.prepare_photo(path))
            if score is None:
                return
            scores = self.ml_scores.setdefault(job_id, [])
            scores.append(score * max(0.1, t.settings["failure_sensitivity"]))
            self._record(job, layer, score)
            if dets:
                log.info("ml: %s layer %s score %.3f (%d boxes)", path.name, layer, score, len(dets))
            alert = ml_detect.phone_verdict(scores)
        else:
            mon = self.jobs.get(job_id)
            if mon is None:
                roi = [float(v) for v in t.settings["render_roi"].split(",")]
                mon = self.jobs[job_id] = JobMonitor(roi)
            score = mon.add(path)
            alert = mon.verdict(score, t.settings["failure_sensitivity"])
            if score is not None:
                self._record(job, layer, score)
        if alert and not job["failure"].get("alert") and job["status"] not in ENDED:
            t.on_failure_suspected(job, path.name, score, source="ml" if self.ml else "pixels")

    def _camera_loop(self):
        from . import ml_detect
        t = self.tracker
        while True:
            time.sleep(ml_detect.CAM_EVERY)
            try:
                job = t.active_job()
                if (not job or job["status"] != "printing" or not t.settings["failure_detection"]
                        or (t.printer.get("layer") or 0) < 1):
                    continue
                frame, seq, at = self.camera.latest(wait=8)
                if frame is None or time.time() - at > 30:
                    continue
                score, dets = self.ml.detect(frame)
                if score is None:
                    continue
                w = self.cam_watch.get(job["id"])
                if w is None:
                    w = self.cam_watch[job["id"]] = ml_detect.CameraWatch(*self.cam_long)
                alert, adjusted = w.add(score, t.settings["failure_sensitivity"])
                self.cam_long = (w.long_avg, w.long_n)
                with t.lock:
                    job.setdefault("failure", {"scores": [], "alert": None})["camera"] = {
                        "score": round(score, 3), "smoothed": round(adjusted, 3), "at": at}
                if dets:
                    log.info("ml camera: score %.3f smoothed %.3f (%d boxes)", score, adjusted, len(dets))
                if alert and not job["failure"].get("alert"):
                    (t.job_dir(job["id"]) / "failure_camera.jpg").write_bytes(frame)
                    t.on_failure_suspected(job, None, adjusted, source="camera")
            except Exception:
                log.exception("camera watch failed")
