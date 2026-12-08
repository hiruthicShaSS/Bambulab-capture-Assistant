# Bambu capture assistant

Per-layer phone timelapse for the Bambu Lab A1, without touching the printer.

```
printer --MQTT--> server --/capture--> phone (MacroDroid + Open Camera)
                    ^  <---- ack (file name) -----'
                    '  <---- batch .tar --------- (every N photos, and at the end)
dashboard: live layers / captures / uploads, Download all (zip), Download final (stabilized mp4)
```

## Run

On the server (your-server):

```sh
cp .env.example .env   # then fill in printer IP, serial, access code, phone and server URLs
docker compose up -d --build
```

The dashboard runs at `http://192.168.1.10:1060`. Phone side: see [PHONE_SETUP.md](PHONE_SETUP.md).

## What it does

* Tracks each print over MQTT. A layer counts as *printed* when the printer moves to the next one.
* For every finished layer, asks the phone for a photo. If no photo is confirmed within the
  ack timeout, or the phone reports the same file again, it shoots again right away. If the
  printer is already further on, the older layer is marked *missed*.
* Asks the phone for a batch upload every *Batch size* confirmed photos, and once more after the
  print ends. Photos land in `data/jobs/<job>/images/`.
* When the print finishes, fails or is cancelled:
  * **Download all photos** streams a zip of every photo plus `manifest.csv` (file → layer → batch).
  * **Download final video** runs the stabilizer (`app/timelapse.py`, same as
    `timelapse.py` plus the additions below), then downloads the mp4. It reuses
    the video if nothing changed.
* **Photos per layer** (1-5): takes several shots per layer and keeps the steadiest one. On 200 real
  photos, best-of-2 cut frame-to-frame change in the print area from 6.7 to 3.7 (median).
* **Auto-render**: when the last photos of a print arrive, the video renders by itself, so
  "Download final video" is instant (setting *Auto-render at end*).
* **Phone cleanup**: after the video is rendered, the phone is told to delete exactly the photos
  the server has, and it reports back how many it deleted. Also a dashboard button. Setting
  *Delete from phone after video*.
* **Failure detection (experimental, off by default)**: each uploaded photo is aligned to the bed,
  and lasting new material on the bed raises a dashboard banner plus a phone notification
  (optionally pausing the printer). On the sample prints it caught fake spaghetti, but it also
  raised about one false alarm per print (phone re-framed, busy multi-part plates), so it needs
  real failure photos for tuning. `python sim/check_failure.py <photo dir> [--fake-from N]`
  replays a folder. It only sees photos once a batch arrives, so a smaller batch size means
  faster detection.
* **Printer camera**: a live view from the printer's own camera at the top of the dashboard
  (a new frame every 2-8 s, which is what the A1 sends over the LAN). The server only reads the
  camera while a dashboard is open, and stops 30 s after the last viewer. `PRINTER_CAMERA=0`
  turns it off.
* **Device status** (top right): the phone's battery and charging state, battery and hottest-sensor
  temperature, free storage, photos on the phone, uptime and whether Open Camera is in front
  (asked every minute through the macro's `/status` trigger); and the printer's nozzle and bed
  temperatures, fan, speed, Wi-Fi signal and error/HMS codes from its MQTT reports. Chips turn
  amber or red when something needs attention.
* You can drop photos or a zip onto the dashboard to add them by hand. **Capture now** and
  **Upload from phone now** are for testing.

Settings (batch size, timeouts, phone URL, video options) are edited on the dashboard and saved
in `data/settings.json`. Environment variables in `docker-compose.yml` only set the first defaults.

## Local testing without printer or phone

```powershell
$env:DEBUG_API="1"; $env:PHONE_URL="http://127.0.0.1:8099"; python main.py
```
```powershell
python sim/fake_phone.py /path/to/sample/photos --drop 0.15
```
```powershell
python sim/fake_print.py --layers 40 --interval 2
```

`fake_phone` takes "photos" from a folder, drops 15 % of shutter presses, sends acks and uploads tar
batches. `fake_print` plays layer reports through `/api/debug/report` (`--cancel-at 16` tests
a cancelled print).

## API

| Method | Path | |
|---|---|---|
| GET | `/api/state?job=` | everything the dashboard shows |
| POST | `/api/settings` | JSON with any settings to change |
| GET/POST | `/api/phone/ack?layer=&file=&job=&sample=` | phone: photo saved |
| GET/POST | `/api/phone/status?bat=&st=&bt=&ct=&tot=&free=&n=&up=&front=` | phone: health report |
| POST | `/api/phone/batch?job=&batch=` | phone: raw tar/zip/jpg body or multipart |
| POST | `/api/capture` | shoot now |
| POST | `/api/jobs/{id}/flush` | ask the phone to upload now |
| POST | `/api/jobs/{id}/upload` | manual upload (multipart `files`) |
| GET | `/api/jobs/{id}/download/all` | zip |
| POST | `/api/jobs/{id}/render[?force=1]` | start the render |
| GET | `/api/jobs/{id}/download/final` | mp4 |
| GET | `/api/printer/camera.jpg?after=N` | newest printer camera frame; waits up to 8 s for one newer than frame N (`X-Frame` header) |
