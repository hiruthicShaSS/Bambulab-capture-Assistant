"""HTTP API + dashboard."""
import io
import os
import re
import shutil
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse

from . import render
from .archive import extract_images, stream_zip, temp_dir
from .tracker import ENDED, Tracker

STATIC = Path(__file__).with_name("static")


def create_app(tracker: Tracker, printer=None, camera=None) -> FastAPI:
    app = FastAPI(title="Bambu capture assistant")
    tmp_base = tracker.data_dir / "tmp"

    ml = getattr(tracker.monitor, "ml", None)

    def get_job(job_id):
        job = tracker.jobs.get(job_id)
        if not job:
            raise HTTPException(404, "no such job")
        return job

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (STATIC / "index.html").read_text(encoding="utf-8")

    @app.get("/kiosk", response_class=HTMLResponse)
    def kiosk():
        return (STATIC / "kiosk.html").read_text(encoding="utf-8")

    @app.get("/api/state")
    def state(job: str | None = None):
        with tracker.lock:
            sel = tracker.jobs.get(job) if job else None
            sel = sel or tracker.active_job() or tracker.latest_job()
            jobs = sorted(tracker.jobs.values(), key=lambda j: -j["started_at"])
            return {
                "now": time.time(),
                "printer": tracker.printer,
                "phone": tracker.phone_status,
                "ack_mode_active": tracker.ack_mode(),
                "camera": camera.status() if camera else None,
                "ml": ml.status() if ml else None,
                "device": tracker.device,
                "agent": {**tracker.agent, "driving": tracker.phone_driving()},
                "settings": tracker.settings.values,
                "jobs": [{"id": j["id"], "name": j["name"], "status": j["status"],
                          "started_at": j["started_at"]} for j in jobs[:50]],
                "job": tracker.detail(sel) if sel else None,
                "events": [e for e in tracker.events if not sel or e["job"] in (None, sel["id"])][-40:],
            }

    @app.post("/api/settings")
    async def settings(request: Request):
        try:
            tracker.settings.update(await request.json())
        except (ValueError, TypeError) as ex:
            raise HTTPException(400, str(ex))
        return tracker.settings.values

    # ---------------------------------------------------------------- phone -> server

    @app.api_route("/api/phone/ack", methods=["GET", "POST"])
    def ack(layer: str | None = None, file: str | None = None, job: str | None = None,
            sample: str | None = None):
        def clean(v):
            # MacroDroid leaves unknown magic text like "[lv=layer]" or empty strings in place
            return None if v is None or v.strip() == "" or "[" in v or "{" in v else v.strip()
        layer, file, job, sample = map(clean, (layer, file, job, sample))
        try:
            layer = int(float(layer)) if layer else None
        except ValueError:
            layer = None
        return tracker.on_ack(layer=layer, file=file, job_id=job, sample=sample)

    @app.api_route("/api/phone/status", methods=["GET", "POST"])
    def phone_status(request: Request):
        # the macro's /status reply: bat, st, bt, ct, tot, free, n, up, mbat, mbt, mpow, front
        tracker.on_phone_status(dict(request.query_params))
        return {"ok": True}

    @app.api_route("/api/phone/deleted", methods=["GET", "POST"])
    def phone_deleted(job: str | None = None, result: str | None = None,
                      deleted: str | None = None, left: str | None = None):
        # the macro sends result="<deleted> <left>"
        nums = [int(x) for x in re.findall(r"\d+", result or "")] or [int(x) for x in re.findall(r"\d+", f"{deleted or 0} {left or 0}")]
        nums += [0, 0]
        job = job if job and "{" not in job and "[" not in job else None
        return tracker.on_phone_deleted(job, nums[0], nums[1])

    @app.post("/api/agent/sync")
    async def agent_sync(request: Request):
        """Check-in from the phone's standalone capture agent (phone/agent.py). Photos follow
        through /api/phone/batch?job=<our job id>."""
        return tracker.merge_agent(await request.json())

    @app.post("/api/phone/batch")
    async def batch(request: Request, job: str | None = None, batch: str | None = None,
                    name: str | None = None):
        j = tracker.jobs.get(job) if job and "[" not in job and "{" not in job else None
        j = j or tracker.active_job() or tracker.latest_job()
        if not j:
            raise HTTPException(409, "no job")
        batch_id = int(batch) if batch and batch.isdigit() else None
        work = temp_dir(tmp_base)
        try:
            raw = work / "upload.bin"
            ctype = request.headers.get("content-type", "")
            if ctype.startswith("multipart/"):
                form = await request.form()
                images = []
                for i, (_, f) in enumerate(form.multi_items()):
                    if hasattr(f, "read"):
                        part = work / f"part{i}.bin"
                        with open(part, "wb") as w:
                            shutil.copyfileobj(f.file, w)
                        images += extract_images(part, work / f"x{i}", f.filename or f"upload{i}.jpg")
            else:
                with open(raw, "wb") as w:
                    async for chunk in request.stream():
                        w.write(chunk)
                if raw.stat().st_size == 0:
                    raise HTTPException(400, "empty body")
                images = extract_images(raw, work / "x", name or f"upload_{int(time.time())}.jpg")
            added = tracker.receive_images(j, images, batch_id)
            return {"ok": True, "job": j["id"], "received": len(images), "new": added}
        except ValueError as ex:
            raise HTTPException(400, str(ex))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # ---------------------------------------------------------------- dashboard actions

    @app.post("/api/capture")
    def capture_now():
        if not tracker.manual_capture():
            raise HTTPException(409, "no active print")
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/flush")
    def flush(job_id: str):
        job = get_job(job_id)
        if tracker.inflight_batch(job):
            raise HTTPException(409, "a batch is already on its way")
        b = tracker.request_batch(job, reason="manual")
        return {"ok": b["status"] != "failed", "batch": b}

    @app.post("/api/jobs/{job_id}/upload")
    async def manual_upload(job_id: str, files: list[UploadFile]):
        job = get_job(job_id)
        work = temp_dir(tmp_base)
        try:
            images = []
            for i, f in enumerate(files):
                part = work / f"part{i}.bin"
                with open(part, "wb") as w:
                    shutil.copyfileobj(f.file, w)
                images += extract_images(part, work / f"x{i}", f.filename or f"upload{i}.jpg")
            added = tracker.receive_images(job, images)
            return {"ok": True, "received": len(images), "new": added}
        except ValueError as ex:
            raise HTTPException(400, str(ex))
        finally:
            shutil.rmtree(work, ignore_errors=True)

    @app.post("/api/jobs/{job_id}/phone-cleanup")
    def phone_cleanup(job_id: str):
        job = get_job(job_id)
        if job["status"] not in ENDED:
            raise HTTPException(409, "print is still running")
        n = tracker.cleanup_phone(job, reason="dashboard", retry_requested=True)
        return {"ok": True, "requested": n}

    @app.post("/api/jobs/{job_id}/failure/dismiss")
    def failure_dismiss(job_id: str):
        tracker.dismiss_failure(get_job(job_id))
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/end")
    def end(job_id: str):
        job = get_job(job_id)
        with tracker.lock:
            tracker.end_job(job, "stopped")
        return {"ok": True}

    @app.delete("/api/jobs/{job_id}")
    def delete(job_id: str):
        job = get_job(job_id)
        if job["status"] not in ENDED:
            raise HTTPException(409, "job is still running")
        with tracker.lock:
            tracker.jobs.pop(job_id, None)
        shutil.rmtree(tracker.job_dir(job_id), ignore_errors=True)
        return {"ok": True}

    def _serve_thumb(path: Path, w: int, cache: str = "no-store"):
        from PIL import Image, ImageOps
        w = max(80, min(int(w), 2000))
        thumb = path.with_name(f".thumb_{w}_{path.name}")
        if not thumb.exists():
            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((w, w))
                im.convert("RGB").save(thumb, "JPEG", quality=82)
        return FileResponse(thumb, media_type="image/jpeg", headers={"Cache-Control": cache})

    @app.get("/api/ml/img/{token}")
    def ml_image(token: str):
        """One-time picture hand-off to the ML container (it fetches pictures by URL)."""
        data = ml.take(token) if ml else None
        if data is None:
            raise HTTPException(404)
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/api/jobs/{job_id}/failure.jpg")
    def failure_image(job_id: str, w: int = 900):
        """The picture behind the failure alert: the printer camera frame or the phone photo."""
        job = get_job(job_id)
        fa = (job.get("failure") or {}).get("alert") or {}
        cam = tracker.job_dir(job_id) / "failure_camera.jpg"
        if fa.get("source") == "camera" and cam.exists():
            return _serve_thumb(cam, w)
        if fa.get("file"):
            photo = tracker.job_dir(job_id) / "images" / fa["file"]
            if photo.exists():
                return _serve_thumb(photo, w)
        return latest(job_id, w)

    @app.get("/api/jobs/{job_id}/latest.jpg")
    def latest(job_id: str, w: int = 900):
        job = get_job(job_id)
        imgs = render.ordered_images(tracker, job)
        if not imgs:
            raise HTTPException(404, "no photos yet")
        return _serve_thumb(imgs[-1][1], w, cache="no-store")

    @app.get("/api/jobs/{job_id}/frames")
    def job_frames(job_id: str, file: str | None = None, layer: int | None = None,
                   before: int = 5, after: int = 5):
        job = get_job(job_id)
        imgs = render.ordered_images(tracker, job)
        if not imgs:
            return {"center": None, "total": 0, "frames": []}
        before = max(0, min(before, 20))
        after = max(0, min(after, 20))
        idx = None
        if file:
            for i, (_, p) in enumerate(imgs):
                if p.name == file:
                    idx = i
                    break
        if idx is None and layer is not None:
            # Prefer exact layer match (last sample of that layer), else closest layer
            exact = [i for i, (l, _) in enumerate(imgs) if l == layer]
            if exact:
                idx = exact[-1]
            else:
                valid = [(abs(l - layer), i) for i, (l, _) in enumerate(imgs) if l is not None]
                if valid:
                    idx = min(valid)[1]
        if idx is None:
            idx = len(imgs) - 1
        start = max(0, idx - before)
        end = min(len(imgs), idx + after + 1)
        frames = []
        for i in range(start, end):
            l, p = imgs[i]
            meta = job["files"].get(p.name, {})
            frames.append({
                "index": i,
                "file": p.name,
                "layer": l,
                "sample": meta.get("sample"),
                "batch": meta.get("batch"),
                "acked_at": meta.get("acked_at"),
                "is_center": i == idx,
                "offset": i - idx,
            })
        return {"center": idx, "total": len(imgs), "frames": frames}

    @app.get("/api/jobs/{job_id}/photo/{filename}")
    def job_photo(job_id: str, filename: str, w: int = 1200):
        job = get_job(job_id)
        safe = Path(filename).name
        if safe != filename or safe.startswith("."):
            raise HTTPException(400, "invalid filename")
        p = tracker.job_dir(job["id"]) / "images" / safe
        if not p.exists():
            raise HTTPException(404, "photo not found")
        return _serve_thumb(p, w, cache="public, max-age=86400")

    @app.get("/api/jobs/{job_id}/layer/{layer_num}/photo.jpg")
    def layer_photo(job_id: str, layer_num: int, w: int = 320):
        job = get_job(job_id)
        imgs = render.ordered_images(tracker, job)
        matches = [p for l, p in imgs if l == layer_num]
        if not matches:
            raise HTTPException(404, "no photo for this layer")
        return _serve_thumb(matches[-1], w, cache="public, max-age=3600")

    @app.get("/api/jobs/{job_id}/download/all")
    def download_all(job_id: str):
        job = get_job(job_id)
        imgs = render.ordered_images(tracker, job)
        if not imgs:
            raise HTTPException(404, "no photos uploaded")
        lines = ["file,layer,batch"]
        entries = []
        for layer, p in imgs:
            meta = job["files"][p.name]
            lines.append(f"{p.name},{'' if layer is None else layer},{meta.get('batch') or ''}")
            entries.append((f"{job['id']}/{p.name}", p))
        entries.append((f"{job['id']}/manifest.csv", ("\n".join(lines) + "\n").encode()))
        return StreamingResponse(
            stream_zip(entries), media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{job["id"]}_photos.zip"'})

    @app.post("/api/jobs/{job_id}/render")
    def start_render(job_id: str, force: bool = False):
        job = get_job(job_id)
        if not force and render.render_is_current(tracker, job):
            return {"ok": True, "status": "done"}
        render.start_render(tracker, job)
        return {"ok": True, "status": job["render"]["status"], "render": job["render"]}

    @app.get("/api/jobs/{job_id}/download/final")
    def download_final(job_id: str):
        job = get_job(job_id)
        out = tracker.job_dir(job_id) / "final.mp4"
        if not out.exists():
            raise HTTPException(404, "not rendered yet")
        return FileResponse(out, media_type="video/mp4", filename=f"{job_id}.mp4")

    # ---------------------------------------------------------------- debugging

    if os.getenv("DEBUG_API") == "1":
        @app.post("/api/debug/report")
        async def debug_report(request: Request):
            tracker.on_printer_connection(True)
            tracker.on_report(await request.json())
            return {"ok": True}

    if camera is not None:
        @app.get("/api/printer/camera.jpg")
        def printer_camera(after: int = 0):
            """Live view: the newest printer camera frame. With `after` (the X-Frame of the frame
            you have), waits up to 8 s for a newer one, so a loop of requests is a live feed."""
            jpg, seq, at = camera.latest(after=after)
            if jpg is None:
                raise HTTPException(503, camera.error or "no frame from the printer camera yet")
            return Response(jpg, media_type="image/jpeg",
                            headers={"Cache-Control": "no-store", "X-Frame": str(seq),
                                     "X-Frame-Age": f"{time.time() - at:.1f}"})

    if printer is not None:
        @app.post("/api/printer/refresh")
        def refresh():
            printer.pushall()
            return {"ok": True}

    return app
