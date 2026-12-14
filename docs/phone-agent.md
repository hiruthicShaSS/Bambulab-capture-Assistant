# Standalone phone agent (keeps shooting when the server is down)

The agent ([phone/agent.py](../phone/agent.py)) runs in Termux on the capture phone. It connects
to the printer itself and presses the shutter through the MacroDroid macro on the same phone,
using the server's own capture logic ([app/tracker.py](../app/tracker.py)). So a print gets one
photo per layer even while the server is down, restarting, or not yet started.

```
printer (MQTT) ──► agent (Termux, 127.0.0.1:8090) ──► MacroDroid (127.0.0.1:8080/capture)
                         ▲                                   │
                         └──────── ack: photo file name ─────┘
                         │
                         └─ every 10 s, when reachable ──► server: /api/agent/sync (jobs, layers, phone health)
                                                           server: /api/phone/batch (photos, from DCIM/OpenCamera)
```

- **While the agent checks in,** the server takes no photos itself. It shows "Photos: phone agent"
  on the dashboard, and still does everything else: dashboard, failure detection, pause, video,
  deleting the photos from the phone.
- **While the server is down,** the agent keeps capturing, retrying and marking missed layers exactly
  as the server would. Photos stay in `DCIM/OpenCamera`, and the layer records stay in the agent's
  data folder, which survives agent restarts.
- **When the server is back,** the agent sends everything it has not seen yet, including prints that
  started and ended while the server was down. The server then scores the photos and renders the
  video as usual.
- **If the agent stops checking in for 30 s,** the server takes over the captures again. When the
  agent comes back, it takes over again. The server also fetches the photos it took itself.
  `capture_driver` (`auto` by default, or `phone` / `server`) forces one side.

What only the server does: failure detection, the dashboard, video rendering. They catch up with
the backlog when the server returns.

## Install

Needs Termux (F-Droid build) on the phone. Optional: Termux:Boot, so the agent starts with the phone.

1. On the computer, with the phone on adb:

   ```powershell
   python phone/make_agent.py --server http://192.168.31.222:1060 --push --adb F:\Android\Sdk\platform-tools\adb.exe
   ```

   The bundle's `.env` gets the printer serial and access code from the repo's `.env`.
   `phone/dist/` is gitignored.
2. In Termux:

   ```
   bash /sdcard/Download/bambu-agent/setup.sh
   ```

   The first run asks for storage access (allow it, then run it again). It installs Python,
   `paho-mqtt` and `requests`, copies the agent to `~/bambu-agent` and starts it.
3. Android settings: set Termux's battery use to **Unrestricted**. On Samsung, also add it to
   **Never sleeping apps**. Otherwise Android stops it in the background.

Check it: `curl -s 127.0.0.1:8090/` in Termux, or the dashboard's "Photos: phone agent" line.
Log: `~/bambu-agent/agent.log`. To update, run step 1 again, then `setup.sh`.

## Notes

- Open Camera must still be in front, as before. The macro's constraint is unchanged.
- The agent is one more MQTT client on the printer, next to the server and Bambuddy.
- The agent learns the printer's current IP from the server, which looks it up in Home Assistant,
  whenever it can reach the server. `PRINTER_IP` in its `.env` is only the starting point.
