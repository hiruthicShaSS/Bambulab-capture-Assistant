# Android & Open Camera Setup

Bambu Capture Assistant uses a dedicated spare Android phone mounted in front of the printer, running **Open Camera** and **MacroDroid**.

## Required Apps

1. **Open Camera** (`net.sourceforge.opencamera`) — free, open-source Android camera app with manual focus/exposure locks and predictable `IMG_YYYYMMDD_HHMMSS.jpg` filenames in `/sdcard/DCIM/OpenCamera`.
2. **MacroDroid** — receives HTTP triggers from the server, taps Open Camera's shutter, packs photos into `.tar` archives, uploads batches, cleans up transferred files, and reports device health.

## Network Setup

- Connect the phone to the **same local Wi-Fi network** as the server and printer.
- **Reserve a static IP (DHCP reservation)** for the phone in your router so `PHONE_URL` does not change across reboots.
  - If the IP ever changes, update **Phone URL** in the dashboard settings.
- Ensure the phone's timezone matches the server's `TZ` setting so `IMG_YYYYMMDD_HHMMSS.jpg` timestamps align with print job start times (stale-file detection compares photo timestamps against `job.started_at`).

## Required Android Permissions

Grant the following to **MacroDroid**:
- **All files access** (`MANAGE_EXTERNAL_STORAGE`): required so MacroDroid's non-root shell commands can read/tar/delete photos in `/sdcard/DCIM/OpenCamera` and upload `/sdcard/Download/bambu_batch.tar`.
- **Accessibility service / UI Interaction**: required so MacroDroid can tap the Open Camera shutter button.
- **Notifications**: required to display print alerts (`/alert`).
- **Disable battery optimization / background restrictions**: set MacroDroid to *Unrestricted* battery usage so Android does not suspend its HTTP server during long prints.

## Open Camera Configuration

For the best timelapse quality and reliable stabilization:
1. **Save location:** Keep the default `/sdcard/DCIM/OpenCamera` (expected by `phone/build_macro.py`).
2. **Filename format:** Keep the default `IMG_YYYYMMDD_HHMMSS.jpg` prefix (`IMG_*.jpg`).
3. **Lock exposure and focus:** Frame your build plate, tap to focus on the center of the bed, and lock both **focus** and **exposure** (and white balance if available) so lighting and focus do not flicker between layers.
4. **Keep screen on:** Enable Open Camera's *Keep display on* option (and plug the phone into power) during prints. MacroDroid only taps the shutter when Open Camera is the active foreground app.

## Camera Mounting & Framing Tips

- Mount the phone rigidly on a tripod or fixed bracket **independent of the printer frame** (or rigidly aligned so vibrations settle quickly).
- For **bed-locked stabilization (`bed` mode)**:
  - Ensure the **print bed** sits comfortably inside the configured ROI (`render_roi`, default `0,0.55,1,0.92`, meaning the lower-middle band from 55% to 92% of image height).
  - Keep good, consistent lighting on the build plate so SIFT has clear features to match across frames.
  - Avoid moving the phone mid-print; if the phone is bumped, the stabilizer will attempt to split/re-align segments, and experimental failure detection may reset or trigger a false alarm.

Next step: configure the MacroDroid macro in [docs/macrodroid-setup.md](macrodroid-setup.md).
