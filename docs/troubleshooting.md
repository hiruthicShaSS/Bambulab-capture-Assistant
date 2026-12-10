# Troubleshooting

## Printer Connection & MQTT

### Dashboard shows printer disconnected
- Verify `PRINTER_IP`, `PRINTER_SERIAL`, and `ACCESS_CODE` in `.env` (restart the container with `docker compose up -d` after changing `.env`).
- Confirm **LAN access / local MQTT** is reachable on TCP port `8883` from the server host.
- Check server logs (`docker compose logs -f`) for MQTT reason codes (e.g., `Not authorized` usually means an incorrect `ACCESS_CODE`).

### Printer camera feed is blank or returns 503
- The built-in camera stream connects to the printer on TCP port `6000` only while a dashboard is open.
- Verify `PRINTER_CAMERA` is not set to `0`.
- Only the A1-style TLS JPEG stream (port `6000`) is supported; X1 RTSP streams are not implemented.
- Some printers allow only a limited number of concurrent camera viewers—close Bambu Studio / Bambu Handy live view if it conflicts.

## Phone Captures & Missed Layers

### Layers are marked `missed` or "No photos for 3 layers in a row" alert fires
- **Open Camera is not in the foreground:** The macro intentionally skips shutter taps if Open Camera is minimized or the screen is locked. Keep the phone plugged in with Open Camera's *Keep display on* enabled.
- **Wrong `PHONE_URL` or `PUBLIC_URL`:** Confirm the phone's IP hasn't changed (set a DHCP reservation) and that `PUBLIC_URL` in dashboard settings is reachable from the phone's Wi-Fi.
- **Duplicate / stale photo acks:** If the phone's timezone does not match the server's `TZ`, `photo_time()` can treat newly captured photos as stale (`taken < job.started_at - 300`). Set `TZ` in `.env` to match the phone's local timezone.
- **Shutter takes longer than 2 seconds:** Check that HDR, night mode, or heavy post-processing is turned off in Open Camera. Increase `ack_timeout` in dashboard settings if needed.

### Phone does not upload batches (batch times out)
- Confirm MacroDroid has **All files access** enabled in Android settings.
- Open the `/upload` block in MacroDroid and verify the `HTTP Request (POST)` action has **Content Body = File → Local File URI** set to `file:///sdcard/Download/bambu_batch.tar`.
- Verify the phone can reach `PUBLIC_URL` (open `http://<server-ip>:1060` in the phone's browser to test).
- For large batches over slow Wi-Fi, reduce `batch_size` or increase `upload_timeout`.

### Phone status chip is missing or shows partial stats
- Non-root sysfs reads (`/sys/class/power_supply/...`, `/sys/class/thermal/...`) are blocked by SELinux on some Android builds. Battery percentage and charging state fall back to MacroDroid magic text (`[battery]`, `[power]`), while CPU temperature or storage may be unavailable on locked-down devices.

## Stabilization & Rendering

### Bed-locked stabilization drifts or fails to align frames
- Check that the **print bed** is clearly visible inside `render_roi` (default `0,0.55,1,0.92`, formatted as `x1,y1,x2,y2` in normalized `0..1` coordinates).
- Ensure consistent lighting and locked focus/exposure in Open Camera.
- If the camera is positioned where the bed is mostly occluded or out of the ROI, try adjusting `render_roi` or switching `render_stabilize` to `scene`.

### Render fails with FFmpeg error
- If running without Docker, verify `ffmpeg` is installed and available on `PATH` (`ffmpeg -version`).
- Check the error tail shown in the dashboard render status or server logs.

## Experimental Failure Detection

### Too many false alarms
- Failure detection is experimental and off by default (`failure_detection=0`).
- Lower `failure_sensitivity` or keep `failure_action=alert` (rather than `pause`) while testing.
- Avoid bumping or reframing the phone during a print.
- Replay a completed job's photo folder offline to inspect scores:
  ```bash
  python sim/check_failure.py /path/to/job/images
  ```
