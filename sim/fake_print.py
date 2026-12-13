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
ap.add_argument("--no-prepare", action="store_true", help="skip simulated pre-print download/calibration stages")
args = ap.parse_args()


def report(**kw):
    requests.post(f"{args.server}/api/debug/report", json=kw, timeout=5).raise_for_status()


base = {"subtask_name": args.name, "gcode_file": "/sdcard/benchy.gcode.3mf",
        "task_id": str(int(time.time())), "total_layer_num": args.layers}

if not args.no_prepare:
    planned = [2, 13, 14, 1, 3, 7, 19]
    for p in (0, 25, 60, 95):
        report(gcode_state="PREPARE", layer_num=0, mc_percent=0, gcode_file_prepare_percent=str(p),
               stg_cur=-1, stg=planned, bed_temper=28, bed_target_temper=65,
               nozzle_temper=30, nozzle_target_temper=0, **base)
        time.sleep(0.6)
    report(gcode_state="PREPARE", layer_num=0, mc_percent=0, gcode_file_prepare_percent="100",
           stg_cur=-1, stg=planned, **base)
    time.sleep(0.8)
    for stg_id, extra in (
        (2, {"bed_temper": 46, "bed_target_temper": 65}),
        (13, {"bed_temper": 65, "bed_target_temper": 65}),
        (14, {"nozzle_temper": 140, "nozzle_target_temper": 140}),
        (1, {}),
        (3, {}),
        (7, {"nozzle_temper": 185, "nozzle_target_temper": 220}),
        (19, {"nozzle_temper": 220, "nozzle_target_temper": 220}),
    ):
        report(gcode_state="RUNNING", layer_num=0, mc_percent=0, stg_cur=stg_id, stg=planned, **extra, **base)
        time.sleep(0.8)
else:
    report(gcode_state="PREPARE", layer_num=0, mc_percent=0, **base)
    time.sleep(1)

for layer in range(1, args.layers + 1):
    if args.cancel_at and layer == args.cancel_at:
        report(gcode_state="FAILED", layer_num=layer, stg_cur=255)
        print("cancelled at", layer)
        raise SystemExit
    if layer > 1 and random.random() < args.skip:
        print("lost report for layer", layer)
    else:
        report(gcode_state="RUNNING", layer_num=layer, stg_cur=0, mc_percent=int(100 * layer / args.layers),
               mc_remaining_time=int((args.layers - layer) * args.interval / 60),
               nozzle_temper=220, nozzle_target_temper=220, bed_temper=65, bed_target_temper=65)
    time.sleep(args.interval)
report(gcode_state=args.end, layer_num=args.layers, stg_cur=255, mc_percent=100)
print("print", args.end)
