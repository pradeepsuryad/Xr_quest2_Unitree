#!/usr/bin/env python3
"""Measure what the latency hooks themselves cost.

Each wrapper from lat_hooks.py is applied to a no-op target and timed against
the bare target, so the difference is the per-call overhead the
instrumentation adds. Also times casadi's opti.stats() on the real G1_29 IK
(called after the hand-off, so it only uses loop slack).

Run from xr_teleoperate/teleop in the unitree_xr env:
    python /path/to/latency/bench_hooks.py
"""
import asyncio
import os
import sys
import tempfile
import time
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["LATENCY_RUN_DIR"] = tempfile.mkdtemp(prefix="latbench_")
sys.path.insert(0, HERE)
import lat_hooks as H  # noqa: E402

N = 20000


def per_call(fn, n=N):
    for _ in range(1000):
        fn()
    best = float("inf")
    for _ in range(5):
        t0 = time.perf_counter_ns()
        for _ in range(n):
            fn()
        best = min(best, (time.perf_counter_ns() - t0) / n)
    return best


def overhead(name, bare, wrapped):
    """Returns ns/call added by the wrapper."""
    b, w = per_call(bare), per_call(wrapped)
    print(f"{name:<44} {(w - b) / 1e3:8.2f} us/call   (bare {b / 1e3:.2f}, hooked {w / 1e3:.2f})")
    return w - b


def main():
    H.install()
    rows = {}
    print(f"{'hook':<44} {'overhead':>8}")
    rows["perf_counter_ns"] = per_call(time.perf_counter_ns) / 1e3
    print(f"{'time.perf_counter_ns() itself':<44} {rows['perf_counter_ns'] * 1e3:8.1f} ns/call")

    # get_tele_data (main thread, every frame): 4 shared-Value reads + 2 stamps + record
    class W:
        def get_tele_data(self):
            return None

        def render_to_xr(self, img):
            return None

    bare_w = W()
    mod = types.SimpleNamespace(TeleVuerWrapper=type("W3", (), {"get_tele_data": lambda self: None,
                                                                "render_to_xr": lambda self, i: None}))
    H._patch_tv_wrapper(mod)
    hooked_w = mod.TeleVuerWrapper()
    us = lambda ns: ns / 1e3  # noqa: E731
    rows["get_tele_data"] = us(overhead("get_tele_data wrapper (per frame)",
                                        bare_w.get_tele_data, hooked_w.get_tele_data))

    # solve_ik wrapper
    class IK:
        def solve_ik(self, *a):
            return None

    ik_bare = IK()
    IKh = type("IKh", (IK,), {"solve_ik": H._wrap_solve_ik(IK.solve_ik)})
    rows["solve_ik"] = us(overhead("solve_ik wrapper (per frame)", lambda: ik_bare.solve_ik(1, 2),
                                   lambda: IKh().solve_ik(1, 2)))

    # ctrl_dual_arm wrapper (stats call excluded here; timed below on the real IK)
    class Ctrl:
        def ctrl_dual_arm(self, q, dq, tau):
            return None

    q = np.zeros(14)
    c_bare = Ctrl()
    Ch = type("Ch", (Ctrl,), {"ctrl_dual_arm": H._wrap_ctrl_dual_arm(Ctrl.ctrl_dual_arm)})
    c_h = Ch()
    H._FS.last_ik = None
    rows["ctrl_dual_arm"] = us(overhead("ctrl_dual_arm wrapper (per frame)",
                                        lambda: c_bare.ctrl_dual_arm(q, q, q), lambda: c_h.ctrl_dual_arm(q, q, q)))

    # publisher thread: clip wrapper + Write tap, per 250 Hz publish
    class Pub:
        def Write(self, sample, timeout=None):
            return True

    class Arm:
        def __init__(self):
            self.msg = types.SimpleNamespace(reserve=[0, 0, 0, 0])
            self.lowcmd_publisher = Pub()

        def clip_arm_q_target(self, target_q, velocity_limit):
            return target_q

    a_bare = Arm()
    Ah = type("Ah", (Arm,), {"clip_arm_q_target": H._wrap_clip(Arm.clip_arm_q_target)})
    a_h = Ah()
    H._install_write_tap(a_h)
    msg = a_h.msg

    def bare_pub():
        a_bare.clip_arm_q_target(q, 20.0)
        a_bare.lowcmd_publisher.Write(msg)

    def hooked_pub():
        a_h.clip_arm_q_target(q, 20.0)
        a_h.lowcmd_publisher.Write(msg)

    rows["publish"] = us(overhead("clip + Write wrappers (per publish, 250 Hz)", bare_pub, hooked_pub))

    # Vuer process: msgpack unpack wrapper + HAND_MOVE handler wrapper, per message
    import msgpack
    import fake_headset
    payload = msgpack.packb(fake_headset.hand_event(0.0), use_bin_type=True)
    srv = types.SimpleNamespace(unpackb=msgpack.unpackb,
                                VuerSession=type("VS", (), {"send": lambda self, e: None, "uplink_queue": [b""]}))
    H._patch_vuer_server(srv)
    rows["unpackb"] = us(overhead("Vuer unpackb wrapper (per message)",
                                  lambda: msgpack.unpackb(payload, raw=False),
                                  lambda: srv.unpackb(payload, raw=False)))

    async def bare_handler(self, event, session, fps=60):
        return None

    hooked_handler = H._wrap_handler(bare_handler, "pose")
    ws = types.SimpleNamespace(closed=True, _reader=object())
    session = types.SimpleNamespace(CURRENT_WS_ID="bench", socket=ws)
    event = types.SimpleNamespace(ts=time.time(), etype="HAND_MOVE", _lat_rx_ns=1, _lat_rx_wall_ns=1,
                                  _lat_nbytes=1, _lat_has_ts=1)

    async def handler_bench():
        await hooked_handler(None, event, session)  # first call starts probes once
        res = {}
        for name, fn in (("bare", bare_handler), ("hooked", hooked_handler)):
            best = float("inf")
            for _ in range(5):
                t0 = time.perf_counter_ns()
                for _ in range(N):
                    await fn(None, event, session)
                best = min(best, (time.perf_counter_ns() - t0) / N)
            res[name] = best
        return res

    r = asyncio.run(handler_bench())
    rows["handler"] = (r["hooked"] - r["bare"]) / 1e3
    print(f"{'HAND_MOVE handler wrapper (per message)':<44} {rows['handler']:8.2f} us/call   "
          f"(bare {r['bare'] / 1e3:.2f}, hooked {r['hooked'] / 1e3:.2f})")

    # opti.stats() on the real IK, after a real solve (runs after the hand-off stamp)
    try:
        import logging_mp
        logging_mp.basicConfig(level=logging_mp.WARNING)
        sys.path.append(os.path.dirname(os.getcwd()))
        from teleop.robot_control.robot_arm_ik import G1_29_ArmIK
        ik = G1_29_ArmIK()
        L = np.eye(4); L[:3, 3] = [0.25, 0.25, 0.1]
        R = np.eye(4); R[:3, 3] = [0.25, -0.25, 0.1]
        ik.solve_ik(L, R, np.zeros(14), np.zeros(14))
        rows["ik_stats"] = per_call(lambda: ik.opti.stats(), n=2000) / 1e3
        print(f"{'opti.stats() after hand-off (per frame)':<44} {rows['ik_stats']:8.2f} us/call")
    except Exception as e:
        print(f"opti.stats() timing skipped: {e!r}")

    main_thread = rows["get_tele_data"] + rows["solve_ik"] + rows["ctrl_dual_arm"]
    print(f"\nMain thread, inside the measured chain: {main_thread:.2f} us per frame "
          f"(+ {rows.get('ik_stats', float('nan')):.1f} us stats call after the hand-off)")
    print(f"Publisher thread: {rows['publish']:.2f} us per publish")
    print(f"Vuer process: {rows['unpackb'] + rows['handler']:.2f} us per pose message")


if __name__ == "__main__":
    main()
