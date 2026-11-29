#!/usr/bin/env python3
"""Validation client that stands in for the Quest browser. Not used for reported numbers.

Speaks Vuer's WebSocket protocol (msgpack): sends INIT, then HAND_MOVE (or
CONTROLLER_MOVE) and CAMERA_MOVE at 30 Hz with ts = wall clock in seconds at
millisecond resolution, like the Vuer JS client (Date.now()/1e3). It drains
everything the server sends (video frames) and, like a browser, answers server
pings automatically (aiohttp does this).

With --sync-port it also runs the clock-sync exchange against sync_server.py
before and after streaming, using Date.now()-style integer milliseconds. Its
"headset clock" is this machine's CLOCK_REALTIME, so the true offset to the PC
clock (CLOCK_MONOTONIC) is known: it is written to fake_truth.csv so analyze.py
can check that the offset method recovers it.
"""
import argparse
import asyncio
import json
import math
import os
import ssl
import time

import aiohttp
import msgpack
import numpy as np

CONST_HEAD = np.array([[1, 0, 0, 0], [0, 1, 0, 1.5], [0, 0, 1, -0.2], [0, 0, 0, 1]], float)
CONST_LEFT = np.array([[1, 0, 0, -0.15], [0, 1, 0, 1.13], [0, 0, 1, -0.3], [0, 0, 0, 1]], float)
CONST_RIGHT = np.array([[1, 0, 0, 0.15], [0, 1, 0, 1.13], [0, 0, 1, -0.3], [0, 0, 0, 1]], float)


def date_now_ms():
    return time.time_ns() // 1_000_000


def col_major(m):
    return [float(v) for v in m.flatten(order="F")]


def wrist(base, t, phase):
    m = base.copy()
    m[0, 3] += 0.08 * math.sin(2 * math.pi * 0.40 * t + phase)
    m[1, 3] += 0.06 * math.sin(2 * math.pi * 0.30 * t + phase)
    m[2, 3] += 0.05 * math.sin(2 * math.pi * 0.50 * t + phase)
    return m


def hand_event(t):
    left, right = wrist(CONST_LEFT, t, 0.0), wrist(CONST_RIGHT, t, 1.0)
    state = {"pinch": False, "pinchValue": 0.1, "squeeze": False, "squeezeValue": 0.0}
    return {"ts": date_now_ms() / 1e3, "etype": "HAND_MOVE", "key": "hands",
            "value": {"left": col_major(left) * 25, "right": col_major(right) * 25,
                      "leftState": state, "rightState": state}}


def controller_event(t):
    left, right = wrist(CONST_LEFT, t, 0.0), wrist(CONST_RIGHT, t, 1.0)
    state = {"trigger": False, "triggerValue": 0.0, "squeeze": False, "squeezeValue": 0.0,
             "thumbstick": False, "thumbstickValue": [0.0, 0.0], "aButton": False, "bButton": False}
    return {"ts": date_now_ms() / 1e3, "etype": "CONTROLLER_MOVE", "key": "motionControllers",
            "value": {"left": col_major(left), "right": col_major(right),
                      "leftState": state, "rightState": state}}


def camera_event():
    return {"ts": date_now_ms() / 1e3, "etype": "CAMERA_MOVE", "key": "defaultCamera",
            "value": {"camera": {"matrix": col_major(CONST_HEAD)}}}


async def run_sync(session, host, port, label, truth_path, n=200, gap=0.015):
    async with session.ws_connect(f"wss://{host}:{port}/ws", ssl=False) as ws:
        await ws.send_str(json.dumps({"type": "hello", "label": label, "ua": "fake_headset"}))
        prev = None
        truth = []
        for i in range(n):
            truth.append(time.time_ns() - time.perf_counter_ns())
            t1 = date_now_ms()
            await ws.send_str(json.dumps({"type": "ping", "i": i, "t1": t1, "p1": 0, "prev": prev}))
            await ws.receive()
            t4 = date_now_ms()
            prev = {"i": i, "t4": t4, "p4": 0}
            await asyncio.sleep(gap)
        await ws.send_str(json.dumps({"type": "done", "prev": prev}))
        reply = json.loads((await ws.receive()).data)
    new = not os.path.exists(truth_path)
    with open(truth_path, "a") as f:
        if new:
            f.write("label,theta_true_ns_min,theta_true_ns_max\n")
        f.write(f"{label},{min(truth)},{max(truth)}\n")
    print(f"[fake] sync '{label}': {reply}", flush=True)


async def stream(session, host, port, input_mode, duration, rate):
    rx = {"msgs": 0, "bytes": 0}
    async with session.ws_connect(f"wss://{host}:{port}/", ssl=False, max_msg_size=0) as ws:
        async def drain():
            async for msg in ws:
                rx["msgs"] += 1
                rx["bytes"] += len(msg.data) if isinstance(msg.data, (bytes, str)) else 0

        drainer = asyncio.ensure_future(drain())
        await ws.send_bytes(msgpack.packb({"etype": "INIT", "ts": date_now_ms() / 1e3,
                                           "value": {"userAgent": "fake_headset"}}, use_bin_type=True))
        make = hand_event if input_mode == "hand" else controller_event
        period = 1.0 / rate
        t_start = time.perf_counter()
        k = 0
        while True:
            t = time.perf_counter() - t_start
            if t >= duration:
                break
            await ws.send_bytes(msgpack.packb(make(t), use_bin_type=True))
            await ws.send_bytes(msgpack.packb(camera_event(), use_bin_type=True))
            k += 1
            await asyncio.sleep(max(0.0, t_start + k * period - time.perf_counter()))
        drainer.cancel()
    print(f"[fake] sent {k} pose messages in {duration:.0f}s; received {rx['msgs']} msgs "
          f"({rx['bytes'] / 1e6:.1f} MB)", flush=True)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8012)
    ap.add_argument("--input", choices=["hand", "controller"], default="hand")
    ap.add_argument("--duration", type=float, default=40.0)
    ap.add_argument("--rate", type=float, default=30.0)
    ap.add_argument("--sync-port", type=int, default=0, help="0 = no clock sync")
    ap.add_argument("--run-dir", default=".")
    args = ap.parse_args()
    truth = os.path.join(args.run_dir, "fake_truth.csv")
    async with aiohttp.ClientSession() as session:
        if args.sync_port:
            await run_sync(session, args.host, args.sync_port, "before", truth)
        await stream(session, args.host, args.port, args.input, args.duration, args.rate)
        if args.sync_port:
            await run_sync(session, args.host, args.sync_port, "after", truth)


if __name__ == "__main__":
    asyncio.run(main())
