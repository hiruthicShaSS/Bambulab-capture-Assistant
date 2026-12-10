# MacroDroid Setup

The phone runs a single MacroDroid macro named **Bambu Capture Assistant**, which listens on MacroDroid's built-in HTTP server (port `8080`) for five triggers.

Every request from the server includes `cb=<PUBLIC_URL>` in the query string, so the macro does not hardcode your server's IP address.

## Trigger & Action Specification

All five triggers are MacroDroid **HTTP Server Request** triggers whose query parameters are stored in the local dictionary variable `q` (and shell output in local string variable `out`):

| Trigger Path | Phone Actions | Callback to Server |
| --- | --- | --- |
| `/capture?layer&job&sample&cb` | Only if **Open Camera** is in the foreground: UI-tap the shutter button, pause 2 s, run shell command to get newest `IMG_*.jpg` basename → `out` | `GET {cb}/api/phone/ack?layer={lv=q[layer]}&job={lv=q[job]}&sample={lv=q[sample]}&file={lv=out}` |
| `/upload?job&batch&files&cb` | Shell command packs the requested comma-separated `files` (or all `IMG_*.jpg` newer than `/sdcard/Download/.bambu_last_upload`) into `/sdcard/Download/bambu_batch.tar` | `POST {cb}/api/phone/batch?job={lv=q[job]}&batch={lv=q[batch]}` with body = `file:///sdcard/Download/bambu_batch.tar` (`application/x-tar`) |
| `/delete?job&batch&files&cb` | Shell command deletes only matching `IMG_*.jpg` / `IMG_*.jpeg` files listed in `files` from `/sdcard/DCIM/OpenCamera`, removes the temp `.tar`, and outputs `<deleted> <left>` | `GET {cb}/api/phone/deleted?job={lv=q[job]}&batch={lv=q[batch]}&result={lv=out}` |
| `/alert?msg&cb` | Shows an Android notification titled `3D print alert` with `{lv=q[msg]}` | *(none)* |
| `/status?cb` | Non-root shell reads battery level/status/temp, hottest thermal zone, `/sdcard` free space (`df -k`), `IMG_` photo count, and `/proc/uptime`; checks whether Open Camera is in foreground | `GET {cb}/api/phone/status?{lv=out}&mbat=[battery]&mbt=[battery_temp]&mpow=[power]&front=1\|0` |

> **Note on `/status`:** Non-root sysfs reads under `/sys/class/power_supply` or `/sys/class/thermal` may be restricted by SELinux on some Android devices. The macro appends MacroDroid's built-in magic text (`[battery]`, `[battery_temp]`, `[power]`) as a fallback, and the server uses whichever values arrive.

## Building the Macro with `phone/build_macro.py`

Because MacroDroid's UI-interaction shutter tap action is tied to your specific phone's screen coordinates/UI element and MacroDroid's HTTP server uses your phone's local IP/port, `phone/build_macro.py` generates the full macro by extending a small starter backup exported from your phone:

1. In **MacroDroid** on your phone:
   - Enable the **HTTP Server** in MacroDroid settings (port `8080`).
   - Create a temporary starter macro named **`3D Printer Timelapse`** containing:
     - Trigger: **HTTP Server Request** (`/capture`)
     - Action: **UI Interaction → Click** configured to tap the **Open Camera** shutter button
     - Constraint: **Application Running → In Foreground → Open Camera** (`net.sourceforge.opencamera`)
   - Export your macros via **Export/Import → Export** to a `.mdr` file (e.g. `backup.mdr`) and copy it to your computer.
2. Run the generator script:
   ```bash
   python phone/build_macro.py backup.mdr bambu_capture.mdr
   ```
   This adds **Bambu Capture Assistant** and disables the temporary **3D Printer Timelapse** macro (so both do not answer `/capture`).
   *(Note: `phone/*.mdr` is gitignored so your personal device backup is not accidentally committed.)*
3. Copy `bambu_capture.mdr` back to your phone and import it in **MacroDroid → Export/Import → Import**.
4. **Post-import verification (important):** Open the **Bambu Capture Assistant** macro in MacroDroid, inspect the **HTTP Request (POST)** action inside the `/upload` block, and verify that **Content Body** is set to **File → Local File URI** with `file:///sdcard/Download/bambu_batch.tar`.

## Testing from the LAN

Test the alert trigger first from any computer on the same network:

```bash
curl -X POST "http://<phone-ip>:8080/alert?msg=hello"
```

You should see a **3D print alert** notification appear on the phone within a second.

To test the status report (with the server running):

```bash
curl -X POST "http://<phone-ip>:8080/status?cb=http://<server-ip>:1060"
```

Then check the dashboard top-right status chips for battery, storage, and Open Camera state.
