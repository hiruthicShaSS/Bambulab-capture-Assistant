"""Plays a print through the server's debug API (server needs DEBUG_API=1).

python sim/fake_print.py --layers 60 --interval 1.5 [--end FINISH|FAILED] [--skip 0.05]
"""
import argparse
import random
import time

import requests

ap = argparse.ArgumentParser()
ap.add_argument("--server", default="http://127.0.0.1:8000")
ap.add_argument("--layers", type=int, default=60)
ap.add_argument("--interval", type=float, default=1.5)
ap.add_argument("--end", default="FINISH")
ap.add_argument("--cancel-at", type=int, default=0)
ap.add_argument("--skip", type=float, default=0.05, help="chance a layer report is lost (MQTT gap)")
ap.add_argument("--name", default="Benchy test")
args = ap.parse_args()


def report(**kw):
    requests.post(f"{args.server}/api/debug/report", json=kw, timeout=5).raise_for_status()


base = {"subtask_name": args.name, "gcode_file": "/sdcard/benchy.gcode.3mf",
        "task_id": str(int(time.time())), "total_layer_num": args.layers}
report(gcode_state="PREPARE", layer_num=0, mc_percent=0, **base)
time.sleep(1)
for layer in range(1, args.layers + 1):
    if args.cancel_at and layer == args.cancel_at:
        report(gcode_state="FAILED", layer_num=layer)
        print("cancelled at", layer)
        raise SystemExit
    if layer > 1 and random.random() < args.skip:
        print("lost report for layer", layer)
    else:
        report(gcode_state="RUNNING", layer_num=layer, mc_percent=int(100 * layer / args.layers),
               mc_remaining_time=int((args.layers - layer) * args.interval / 60))
    time.sleep(args.interval)
report(gcode_state=args.end, layer_num=args.layers, mc_percent=100)
print("print", args.end)
