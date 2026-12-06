#!/usr/bin/env python3
"""
Build a timelapse from per-layer phone photos, with optional stabilization.

Stabilization modes
-------------------
  scene : lock the video to the static scene (printer frame, wall, table).
          Removes phone drift / zoom jumps, but not the bed movement.
  bed   : (default) lock the video to the bed plane. For bed-slinger printers (A1 /
          A1 mini) whose bed sits at a different Y in every photo, this keeps
          the print still and lets the gantry move instead. --roi must cover
          the bed (default 0,0.55,1,0.92; or use --pick-roi).
  none  : plain concatenation (old behaviour).

Alignment works on a downscaled copy (SIFT + RANSAC homography) against a
reference frame; frames that cannot be matched to the reference directly are
matched against recently aligned keyframes, so drift stays bounded.
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

_PROGRESS = {"done": 0, "total": 1, "lo": 0.0, "hi": 0.6}


def progress(frac, msg):
    print(f"PROGRESS {max(0.0, min(1.0, frac)):.3f} {msg}", flush=True)


def _align_tick():
    p = _PROGRESS
    p["done"] += 1
    if p["done"] % 10 == 0:
        progress(p["lo"] + (p["hi"] - p["lo"]) * p["done"] / p["total"], "aligning frames")


SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}

ANALYSIS_WIDTH = 1024
MIN_INLIERS = 25
KEYFRAME_POOL = 6


# --------------------------------------------------------------------- io


def list_images(image_dir: Path):
    imgs = [p for p in image_dir.iterdir() if p.suffix.lower() in SUPPORTED_EXTENSIONS]
    return sorted(imgs, key=lambda p: p.name)


def image_size(path: Path):
    """(w, h) as OpenCV will see it (OpenCV applies EXIF rotation)."""
    with Image.open(path) as im:
        w, h = im.size
        if im.getexif().get(0x0112) in (5, 6, 7, 8):
            w, h = h, w
    return w, h


def load_small_gray(path: Path):
    """Fast decode at reduced size; returns (gray, scale_from_full, (full_w, full_h))."""
    full = image_size(path)
    img = cv2.imread(str(path), cv2.IMREAD_REDUCED_GRAYSCALE_4)
    if img is None:
        return None, None, full
    if img.shape[1] > ANALYSIS_WIDTH:
        img = cv2.resize(img, (ANALYSIS_WIDTH, int(img.shape[0] * ANALYSIS_WIDTH / img.shape[1])),
                         interpolation=cv2.INTER_AREA)
    return img, img.shape[1] / full[0], full


def parse_roi(text):
    vals = [float(v) for v in text.split(",")]
    if len(vals) != 4:
        raise argparse.ArgumentTypeError("ROI must be x0,y0,x1,y1 (fractions 0..1)")
    return vals


# -------------------------------------------------------------- alignment


class Aligner:
    def __init__(self, mode, roi):
        self.mode = mode
        self.roi = roi
        self.sift = cv2.SIFT_create(nfeatures=4000)
        self.matcher = cv2.FlannBasedMatcher({"algorithm": 1, "trees": 5}, {"checks": 64})

    def mask_for(self, gray):
        if not self.roi:
            return None
        h, w = gray.shape
        x0, y0, x1, y1 = self.roi
        m = np.zeros((h, w), np.uint8)
        m[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)] = 255
        return m

    def features(self, gray, mask=None):
        eq = cv2.createCLAHE(2.0, (8, 8)).apply(gray)
        return self.sift.detectAndCompute(eq, mask)

    def match(self, fa, fb):
        """Homography mapping points of frame A into frame B."""
        ka, da = fa
        kb, db = fb
        if da is None or db is None or len(ka) < 8 or len(kb) < 8:
            return None, 0
        knn = self.matcher.knnMatch(da, db, k=2)
        good = [m for m, n in (p for p in knn if len(p) == 2) if m.distance < 0.75 * n.distance]
        if len(good) < MIN_INLIERS:
            return None, len(good)
        src = np.float32([ka[m.queryIdx].pt for m in good])
        dst = np.float32([kb[m.trainIdx].pt for m in good])
        if self.mode == "bed":
            H, inl = cv2.findHomography(src, dst, cv2.USAC_MAGSAC, 3.0)
        else:
            # rigid-ish phone drift: similarity is more stable than a full homography
            A, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC,
                                                 ransacReprojThreshold=3.0)
            H = None if A is None else np.vstack([A, [0, 0, 1]])
        n = int(inl.sum()) if inl is not None else 0
        if H is None or n < MIN_INLIERS or not _sane(H):
            return None, n
        return H, n


def _sane(H):
    # reject degenerate/wild warps
    A = H[:2, :2]
    det = np.linalg.det(A)
    return 0.5 < det < 2.0 and abs(H[2, 0]) < 2e-3 and abs(H[2, 1]) < 2e-3


def compute_transforms(images, mode, roi, ref_index):
    """Returns list of 3x3 homographies (small-image coords -> reference small coords) or None."""
    al = Aligner(mode, roi)

    ref_gray, ref_scale, ref_full = load_small_gray(images[ref_index])
    ref_mask = al.mask_for(ref_gray)
    ref_feat = al.features(ref_gray, ref_mask)
    ref_shape = ref_gray.shape
    print(f"Reference frame #{ref_index}: {images[ref_index].name} "
          f"({len(ref_feat[0])} features)")

    # warped mask used for non-reference frames: ROI is defined in reference coords,
    # so for other frames we map it through the previous frame's estimate.
    n = len(images)
    Hs = [None] * n
    scales = [None] * n
    sizes = [None] * n
    sizes[ref_index] = ref_full
    Hs[ref_index] = np.eye(3)
    scales[ref_index] = ref_scale

    def run(order):
        keyframes = []  # (features, H_to_ref)
        prev_H = np.eye(3)
        for i in order:
            if i == ref_index:
                keyframes = [(ref_feat, np.eye(3))]
                prev_H = np.eye(3)
                continue
            gray, scale, full = load_small_gray(images[i])
            if gray is None:
                print(f"  [{i}] unreadable, skipped")
                continue
            scales[i] = scale
            sizes[i] = full
            mask = None
            if ref_mask is not None:
                # bring the reference ROI into this frame using last good estimate
                inv = np.linalg.inv(prev_H)
                mask = cv2.warpPerspective(ref_mask, inv, (gray.shape[1], gray.shape[0]))
                mask = cv2.dilate(mask, np.ones((31, 31), np.uint8))
            feat = al.features(gray, mask)

            best_H, best_n = al.match(feat, ref_feat)
            if best_n < 4 * MIN_INLIERS:
                for kf_feat, kf_H in keyframes[-KEYFRAME_POOL:]:
                    H, cnt = al.match(feat, kf_feat)
                    if H is not None and cnt > best_n * 1.3:
                        best_H, best_n = kf_H @ H, cnt
            if best_H is None:
                print(f"  [{i}] {images[i].name}: alignment failed ({best_n} matches)")
                continue
            Hs[i] = best_H
            prev_H = best_H
            keyframes.append((feat, best_H))
            if len(keyframes) > 40:
                keyframes = keyframes[:1] + keyframes[-KEYFRAME_POOL:]
            _align_tick()
            if i % 25 == 0:
                print(f"  [{i}/{n}] inliers={best_n}")

    # walk outwards from the reference so keyframes stay temporally close
    run(range(ref_index, n))
    run(range(ref_index, -1, -1))
    return Hs, scales, sizes, ref_scale


def find_segments(images, min_len):
    """Split where consecutive frames stop matching (phone moved / re-zoomed)."""
    sift = cv2.SIFT_create(nfeatures=1500)
    bf = cv2.BFMatcher()

    def feat(path):
        g = cv2.imread(str(path), cv2.IMREAD_REDUCED_GRAYSCALE_8)
        return sift.detectAndCompute(g, None) if g is not None else ([], None),             (g.shape[1] if g is not None else 1)

    def same_view(fa, fb, width):
        (ka, da), (kb, db) = fa, fb
        if da is None or db is None or len(ka) < 10 or len(kb) < 10:
            return False
        good = [m for m, n in (p for p in bf.knnMatch(da, db, k=2) if len(p) == 2)
                if m.distance < 0.75 * n.distance]
        if len(good) < 20:
            return False
        pa = np.float32([ka[m.queryIdx].pt for m in good])
        pb = np.float32([kb[m.trainIdx].pt for m in good])
        # Camera untouched -> plenty of background features that did not move at all,
        # even if a big moving object (toolhead, bed) dominates the matches.
        if (np.linalg.norm(pa - pb, axis=1) < 0.01 * width).sum() >= 15:
            return True
        A, inl = cv2.estimateAffinePartial2D(np.float32([ka[m.queryIdx].pt for m in good]),
                                             np.float32([kb[m.trainIdx].pt for m in good]),
                                             method=cv2.RANSAC, ransacReprojThreshold=3.0)
        if A is None or inl.sum() < 20:
            return False
        scale = np.sqrt(abs(np.linalg.det(A[:, :2])))
        shift = np.hypot(A[0, 2], A[1, 2]) / width
        return 0.85 < scale < 1.18 and shift < 0.12

    print("Checking for camera moves...")
    cuts = [0]
    prev2 = prev1 = None
    for i, p in enumerate(images):
        cur = feat(p)
        if prev1 is not None:
            if not same_view(cur[0], prev1[0], cur[1]):
                if prev2 is not None and same_view(cur[0], prev2[0], cur[1]):
                    # previous frame was a one-off (blur, hand in view): undo its cut
                    if cuts[-1] == i - 1:
                        cuts.pop()
                else:
                    cuts.append(i)
        prev2, prev1 = prev1, cur
    cuts.append(len(images))
    segs = [(a, b) for a, b in zip(cuts, cuts[1:]) if b - a >= min_len]
    dropped = len(images) - sum(b - a for a, b in segs)
    if dropped:
        print(f"Dropping {dropped} frames in camera segments shorter than {min_len}")
    return segs or [(0, len(images))]


def to_full_res(H_small, scale_src, scale_ref):
    S_src = np.diag([scale_src, scale_src, 1.0])
    S_ref_inv = np.diag([1 / scale_ref, 1 / scale_ref, 1.0])
    return S_ref_inv @ H_small @ S_src


def common_crop(Hs_full, src_sizes, ref_size, coverage):
    """Axis-aligned rect (in reference full-res coords) that is valid in `coverage` of frames."""
    W, Hh = ref_size
    lefts, rights, tops, bottoms = [], [], [], []
    for H, size in zip(Hs_full, src_sizes):
        if H is None or size is None:
            continue
        w, h = size
        c = np.float32([[0, 0], [w, 0], [w, h], [0, h]]).reshape(-1, 1, 2)
        q = cv2.perspectiveTransform(c, H).reshape(-1, 2)
        lefts.append(max(q[0, 0], q[3, 0]))
        rights.append(min(q[1, 0], q[2, 0]))
        tops.append(max(q[0, 1], q[1, 1]))
        bottoms.append(min(q[2, 1], q[3, 1]))
    p = coverage * 100
    x0 = max(0.0, np.percentile(lefts, 100 - p))
    x1 = min(W, np.percentile(rights, p))
    y0 = max(0.0, np.percentile(tops, 100 - p))
    y1 = min(Hh, np.percentile(bottoms, p))
    # keep the reference aspect ratio, centred in the valid region
    aspect = W / Hh
    cw, ch = x1 - x0, y1 - y0
    if cw / ch > aspect:
        nw = ch * aspect
        x0 += (cw - nw) / 2
        cw = nw
    else:
        nh = cw / aspect
        y0 += (ch - nh) / 2
        ch = nh
    return x0, y0, cw, ch


# ------------------------------------------------------------------- main


def pick_roi(path):
    img = cv2.imread(str(path))
    scale = 1200 / img.shape[1]
    small = cv2.resize(img, None, fx=scale, fy=scale)
    r = cv2.selectROI("Drag a box around the bed, then press ENTER", small, False)
    cv2.destroyAllWindows()
    x, y, w, h = r
    if w == 0 or h == 0:
        sys.exit("No ROI selected.")
    H, W = small.shape[:2]
    roi = [x / W, y / H, (x + w) / W, (y + h) / H]
    print("ROI: --roi " + ",".join(f"{v:.3f}" for v in roi))
    return roi




# ------------------------------------------------- multi-sample selection


def read_list(path):
    """Lines of 'layer<TAB>image path' in capture order. Layer '-' = unknown."""
    images, layers = [], []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        layer, _, p = line.partition("\t")
        images.append(Path(p))
        layers.append(None if layer.strip() in ("", "-") else int(layer))
    return images, layers


def pick_samples(seg, seg_layers, Hs, scales, ref_scale, ref_shape):
    """When a layer has several photos, keep the one closest to its neighbours (bed-aligned).

    The print hardly changes between shots of one layer, but the toolhead and the
    bed position do. The frame that differs least from the per-pixel median of
    this and the neighbouring layers is the one with the least occlusion and the
    best alignment. Returns the set of frame indices to keep.
    """
    groups = {}
    for i, layer in enumerate(seg_layers):
        if Hs[i] is not None:
            groups.setdefault(("L", layer) if layer is not None else ("F", i), []).append(i)
    if all(len(v) == 1 for v in groups.values()):
        return {i for v in groups.values() for i in v}

    h, w = ref_shape
    cache = {}

    def warped(i):
        # Hs map this frame's analysis-size pixels into the reference's analysis-size pixels
        if i not in cache:
            g, _, _ = load_small_gray(seg[i])
            cache[i] = cv2.warpPerspective(g, Hs[i], (w, h)).astype(np.int16)
        return cache[i]

    keys = list(groups)
    keep = set()
    for k_i, key in enumerate(keys):
        members = groups[key]
        if len(members) == 1:
            keep.add(members[0])
            continue
        near = [i for kk in keys[max(0, k_i - 1):k_i + 2] for i in groups[kk]]
        stack = np.stack([warped(i) for i in near])
        med = np.median(stack, axis=0)
        valid = (stack > 0).all(axis=0)
        scores = {i: float(np.abs(warped(i) - med)[valid].mean()) for i in members}
        keep.add(min(scores, key=scores.get))
        for old in [c for c in cache if c < min(near)]:
            del cache[old]
    return keep


# ------------------------------------------------------------------- main


def main():
    ap = argparse.ArgumentParser(description="Create a (stabilized) timelapse from images ordered by filename.")
    ap.add_argument("input_dir", nargs="?", help="Directory containing images")
    ap.add_argument("--list", help="File with 'layer<TAB>path' lines (used by the server instead of input_dir)")
    ap.add_argument("-o", "--output", default="timelapse.mp4", help="Output video filename")
    ap.add_argument("--fps", type=int, default=30, help="Output FPS (default: 30)")
    ap.add_argument("--crf", type=int, default=18, help="Video quality (18 is visually lossless)")
    ap.add_argument("--stabilize", choices=["scene", "bed", "none"], default="bed",
                    help="What to hold still (default: bed)")
    ap.add_argument("--roi", type=parse_roi, default=[0.0, 0.55, 1.0, 0.92],
                    help="Region used for alignment, as fractions x0,y0,x1,y1 of the reference frame. "
                         "For --stabilize bed, put it around the bed (default 0,0.55,1,0.92)")
    ap.add_argument("--pick-roi", action="store_true", help="Draw the ROI on the reference frame")
    ap.add_argument("--ref", type=float, default=0.5,
                    help="Reference frame position as fraction of the sequence (default 0.5)")
    ap.add_argument("--width", type=int, default=1920, help="Output long edge in px (default 1920, 0 = native)")
    ap.add_argument("--coverage", type=float, default=0.03,
                    help="Fraction of frames allowed to show border when cropping (default 0.03)")
    ap.add_argument("--keep-failed", action="store_true",
                    help="Keep frames that could not be aligned (default: drop them)")
    ap.add_argument("--no-split", action="store_true",
                    help="Don't split the sequence where the phone was moved")
    ap.add_argument("--min-segment", type=int, default=10,
                    help="Drop camera segments shorter than this many frames (default 10)")
    ap.add_argument("--hold-last", type=float, default=0.0, help="Seconds to hold the final frame")
    args = ap.parse_args()

    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg is not installed or not in PATH.")
    if args.list:
        images, layers = read_list(args.list)
    else:
        if not args.input_dir:
            ap.error("give input_dir or --list")
        image_dir = Path(args.input_dir)
        if not image_dir.exists():
            raise FileNotFoundError(image_dir)
        images = list_images(image_dir)
        layers = [None] * len(images)
    if not images:
        raise RuntimeError("No images found.")
    print(f"Found {len(images)} images.")
    progress(0.01, f"{len(images)} photos")

    segments = [(0, len(images))]
    if args.stabilize != "none" and not args.no_split:
        progress(0.02, "checking for camera moves")
        segments = find_segments(images, args.min_segment)
        if len(segments) > 1:
            print(f"Camera moved: split into {len(segments)} segments "
                  + ", ".join(f"{a}-{b - 1}" for a, b in segments))
    _PROGRESS.update(done=0, total=max(1, sum(b - a for a, b in segments)), lo=0.1, hi=0.6)

    roi = args.roi
    if args.pick_roi:
        a, b = segments[0]
        roi = pick_roi(images[a + int(args.ref * (b - a - 1))])

    total_frames = max(1, sum(b - a for a, b in segments))
    out_size = None
    proc = None
    written = 0
    last_frame = None
    for seg_no, (a, b) in enumerate(segments):
        seg = images[a:b]
        seg_layers = layers[a:b]
        ref_index = min(len(seg) - 1, max(0, int(args.ref * (len(seg) - 1))))
        ref_size = image_size(seg[ref_index])

        if args.stabilize == "none":
            Hs_full = [np.eye(3)] * len(seg)
            crop = (0, 0, ref_size[0], ref_size[1])
            keep = set(range(len(seg)))
        else:
            if len(segments) > 1:
                print(f"Segment {seg_no + 1}/{len(segments)}: frames {a}-{b - 1}")
            Hs, scales, src_sizes, ref_scale = compute_transforms(seg, args.stabilize, roi, ref_index)
            ref_gray, _, _ = load_small_gray(seg[ref_index])
            keep = pick_samples(seg, seg_layers, Hs, scales, ref_scale, ref_gray.shape)
            if len(keep) < sum(H is not None for H in Hs):
                print(f"Picked the best photo of each layer: {len(keep)} of {len(seg)} frames kept")
            Hs_full = [None if H is None else to_full_res(H, sc, ref_scale) for H, sc in zip(Hs, scales)]
            failed = sum(H is None for H in Hs_full)
            print(f"Aligned {len(seg) - failed}/{len(seg)} frames.")
            crop = common_crop([H for i, H in enumerate(Hs_full) if i in keep],
                               [s for i, s in enumerate(src_sizes) if i in keep], ref_size, args.coverage)
            print("Crop (ref px): x=%.0f y=%.0f w=%.0f h=%.0f" % crop)

        cx, cy, cw, ch = crop
        if out_size is None:
            long_edge = args.width or int(max(cw, ch))
            out_w = int(round(long_edge * min(1.0, cw / ch)))
            out_h = int(round(long_edge * min(1.0, ch / cw)))
            out_size = (out_w - out_w % 2, out_h - out_h % 2)
            cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                   "-s", f"{out_size[0]}x{out_size[1]}", "-r", str(args.fps), "-i", "-",
                   "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", str(args.crf),
                   "-movflags", "+faststart", args.output]
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        out_w, out_h = out_size
        sx, sy = out_w / cw, out_h / ch
        C = np.array([[sx, 0, -cx * sx], [0, sy, -cy * sy], [0, 0, 1]])

        def emit(frames):
            nonlocal written, last_frame
            for f in frames:
                proc.stdin.write(f.tobytes())
                last_frame = f
                written += 1
                if written % 25 == 0:
                    progress(0.6 + 0.4 * written / total_frames, f"encoding frame {written}")

        last_H = np.eye(3)
        for i, path in enumerate(seg):
            H = Hs_full[i]
            if i not in keep and H is not None:
                continue
            if H is None:
                if not args.keep_failed:
                    continue
                H = last_H
            last_H = H
            img = cv2.imread(str(path))
            if img is None:
                continue
            frame = cv2.warpPerspective(img, C @ H, (out_w, out_h), flags=cv2.INTER_AREA,
                                        borderMode=cv2.BORDER_CONSTANT)
            emit([frame])

    if last_frame is not None and args.hold_last > 0:
        for _ in range(int(args.hold_last * args.fps)):
            proc.stdin.write(last_frame.tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("ffmpeg failed")
    progress(1.0, "done")
    print(f"Created: {args.output} ({written} frames, {out_size[0]}x{out_size[1]})")


if __name__ == "__main__":
    main()
