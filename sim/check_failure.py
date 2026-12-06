"""Runs the failure detector over a folder of photos and prints the scores.

python sim/check_failure.py /path/to/photos [--fake-from 150] [--step 1]
--fake-from N draws growing fake spaghetti on the bed from photo N on, to check it fires.
"""
import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.monitor import JobMonitor  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("folder")
ap.add_argument("--fake-from", type=int, default=0)
ap.add_argument("--step", type=int, default=1, help="use every n-th photo")
ap.add_argument("--limit", type=int, default=0)
ap.add_argument("--roi", default="0,0.55,1,0.92")
ap.add_argument("--dump", default="", help="comma list of photo numbers to save as overlay images")
ap.add_argument("--dump-dir", default=".")
args = ap.parse_args()

imgs = sorted(p for p in Path(args.folder).iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))[::args.step]
if args.limit:
    imgs = imgs[:args.limit]
rng = np.random.default_rng(1)
strands = []


def inject(frame, i):
    if not args.fake_from or i < args.fake_from:
        return
    h, w = frame.shape
    # a spaghetti clump next to the print that keeps growing
    cx, cy = int(w * .45), int(h * .75)
    for _ in range(12):
        pts = np.cumsum(rng.normal(0, 7, (30, 2)), axis=0) + [cx, cy] + rng.normal(0, 4 + 2 * len(strands) ** 0.5, 2)
        strands.append(pts.astype(np.int32))
    under = frame[max(0, cy - 40):cy + 40, max(0, cx - 60):cx + 60].mean()
    color = 25 if under > 128 else 235  # filament that stands out from what is under it
    for s in strands:
        cv2.polylines(frame, [s], False, color, 3)


mon = JobMonitor([float(v) for v in args.roi.split(",")])
first = None
for n, p in enumerate(imgs, 1):
    s = mon.add(p, inject)
    alert = mon.verdict(s)
    if str(n) in args.dump.split(","):
        from app.monitor import DIFF_THRESHOLD, STABLE_SPREAD
        fr = list(mon.frames)
        old = np.stack(fr[:4])
        ref = np.median(old, axis=0).astype(np.uint8)
        stable = (old.max(0).astype(int) - old.min(0)) < STABLE_SPREAD
        d = [cv2.absdiff(f, ref) for f in fr[-3:]]
        lasting = np.minimum(np.minimum(d[0], d[1]), d[2])
        vis = cv2.cvtColor(fr[-1], cv2.COLOR_GRAY2BGR)
        vis[~stable & (mon.roi_mask > 0)] //= 3
        vis[(lasting > DIFF_THRESHOLD) & stable & (mon.roi_mask > 0)] = (0, 0, 255)
        cv2.imwrite(f"{args.dump_dir}/dump{n}.jpg", np.hstack([cv2.cvtColor(ref, cv2.COLOR_GRAY2BGR), vis]))
    if alert and first is None:
        first = n
    if s is not None and (n % 20 == 0 or alert):
        print(f"{n:4d} {p.name} score={s:.4f}{'  ALERT' if alert else ''}")
sc = np.array(mon.scores)
print(f"photos={len(imgs)} scored={len(sc)} median={np.median(sc):.4f} p95={np.percentile(sc, 95):.4f} "
      f"max={sc.max():.4f} first_alert={first}")
