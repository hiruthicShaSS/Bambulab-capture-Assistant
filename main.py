"""Bambu capture assistant: printer MQTT -> phone captures -> batch uploads -> dashboard + timelapse."""
import logging
import os
import threading
from pathlib import Path

import uvicorn

from app.camera import PrinterCamera
from app.monitor import FailureMonitor
from app.phone import Phone
from app.printer import Printer
from app.settings import Settings
from app.tracker import Tracker
from app.web import create_app

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def main():
    data_dir = Path(os.getenv("DATA_DIR", "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(data_dir / "settings.json")
    phone = Phone(settings)
    tracker = Tracker(data_dir, settings, phone)
    tracker.monitor = FailureMonitor(tracker)
    threading.Thread(target=tracker.run, daemon=True, name="tracker").start()

    printer = camera = None
    if os.getenv("PRINTER_IP"):
        printer = Printer(os.environ["PRINTER_IP"], os.environ["PRINTER_SERIAL"], os.environ["ACCESS_CODE"],
                          tracker, port=int(os.getenv("MQTT_PORT", "8883")))
        tracker.printer_control = printer
        printer.start()
        if os.getenv("PRINTER_CAMERA", "1") != "0":
            camera = PrinterCamera(os.environ["PRINTER_IP"], os.environ["ACCESS_CODE"])
    else:
        logging.warning("PRINTER_IP not set: no printer connection (use DEBUG_API=1 to simulate)")

    app = create_app(tracker, printer, camera)
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")), log_level="warning")


if __name__ == "__main__":
    main()
