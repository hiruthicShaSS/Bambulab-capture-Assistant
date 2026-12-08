# Phone setup (MacroDroid)

The phone runs one macro, **Bambu Capture Assistant**, built by
[`phone/build_macro.py`](phone/build_macro.py) and imported over USB on 2026-12-06. The old
**3D Printer Timelapse** macro is still there but disabled (both would answer `/capture`).
`phone/backup_before_change.mdr` is the phone's macro backup from before the change.

## What the macro does

All five triggers are MacroDroid HTTP server requests on port 8080. Their URL parameters land in
the local dictionary `q`. The server sends `cb=<its own URL>` with every request, so the macro has
no server address built in.

| Trigger | Actions | Reply to the server |
|---|---|---|
| `/capture?layer&job&sample&cb` | only if Open Camera is in front: tap the shutter, wait 2 s, newest `IMG_*.jpg` name → `out` | `GET {cb}/api/phone/ack?layer&job&sample&file` |
| `/upload?job&batch&files&cb` | `tar` the listed photos into `/sdcard/Download/bambu_batch.tar` (no list = everything since the last upload) | `POST {cb}/api/phone/batch?job&batch`, body = that file |
| `/delete?job&batch&files&cb` | `rm` the listed `IMG_*.jpg` from `DCIM/OpenCamera`, remove the tar | `GET {cb}/api/phone/deleted?job&batch&result=<deleted> <left>` |
| `/alert?msg&cb` | notification "3D print alert" with `msg` | none |
| `/status?cb` | shell: battery level/status/temp from sysfs, hottest thermal zone, `df` of `/sdcard`, photo count, uptime → `out`; then checks whether Open Camera is in front | `GET {cb}/api/phone/status?<out>&mbat=[battery]&mbt=[battery_temp]&mpow=[power]&front=1\|0` |

The `/status` trigger (dashboard device stats) is not tested on the phone yet: the sysfs reads
may be blocked on some phones, which is why the MacroDroid magic text values ride along.

Tested on the phone over USB: capture + ack, a 2-photo tar upload, a final upload, automatic
deletion after the render (3 deleted, 0 left), and the alert notification.

## Needed on the phone

* MacroDroid **All files access**: granted. The shell steps and the file upload need it.
* Open Camera must be the app in front during a print. Lock focus/exposure in it.
* A **fixed IP**: the phone was on `192.168.1.60` before and is on `192.168.1.61` now.
  Reserve it in the router. If it changes, update *Phone URL* on the dashboard.

## Rebuilding the macro

```powershell
python phone/build_macro.py phone/backup_before_change.mdr phone/bambu_capture.mdr
```

Then push the file to the phone and import it in MacroDroid → Export/Import → Import →
*Clear Existing and Import All*. After importing, check one thing by hand: in the upload block,
the *HTTP Request (POST)* must have Content Body = **File → Local File URI**
`file:///sdcard/Download/bambu_batch.tar`. The generator writes this, but the setting was fixed
in the MacroDroid editor during the first import.

## Test from a computer on the LAN

```powershell
curl.exe -X POST "http://192.168.1.61:8080/alert?msg=hello"
```
