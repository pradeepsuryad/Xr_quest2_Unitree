"""Runtime latency instrumentation for the Quest 2 -> Vuer -> IK -> DDS -> MuJoCo pipeline.

Loaded by teleop_instrumented.py before Unitree's teleop_hand_and_arm.py runs.
No Unitree, televuer, vuer or aiohttp file is modified. Each hook is applied in
memory right after the teleop script imports the module that owns the target,
so the import order (and logging_mp setup) is exactly what the script does on
its own.

Clock: time.perf_counter_ns() is clock_gettime(CLOCK_MONOTONIC) on Linux
(checked in install()). CLOCK_MONOTONIC is system-wide, so stamps from the Vuer
child process, the main process and the patched C++ simulator (which also uses
CLOCK_MONOTONIC) can be subtracted directly.

CSV streams written to $LATENCY_RUN_DIR:
  vuer_rx.csv    Vuer process. One row per HAND_MOVE / CONTROLLER_MOVE / CAMERA_MOVE.
  ws_ping.csv    Vuer process. WebSocket ping -> pong on the headset's connection.
  vuer_send.csv  Vuer process. JPEG encode of each video frame, and packing of each outgoing event.
  vuer_lag.csv   Vuer process. Event-loop lag probe (10 ms sleeps).
  frames.csv     Main process. One row per control-loop iteration.
  publish.csv    Arm publisher thread. One row per rt/lowcmd Write.
"""

import asyncio
import atexit
import importlib.abc
import json
import os
import signal
import struct
import sys
import threading
import time
from collections import OrderedDict, deque
from multiprocessing import Value

perf_ns = time.perf_counter_ns
wall_ns = time.time_ns

RUN_DIR = os.environ.get("LATENCY_RUN_DIR", "")
PING_INTERVAL_S = float(os.environ.get("LATENCY_PING_INTERVAL", "0.25"))
LAG_PROBE_S = 0.010
PING_MAGIC = b"LATP"


# --------------------------------------------------------------------------- CSV logging

def _fmt(v):
    return "" if v is None else str(v)


class CsvLog:
    """Append-only CSV. Hot paths only append a tuple to a deque (thread-safe);
    a background thread writes rows every 0.5 s.

    Each stream is written by one process. A process opens its file on first
    use, so the forked Vuer child never shares a buffered handle with the parent.
    """

    registry = []
    _flusher_pid = None
    _flusher_lock = threading.Lock()

    def __init__(self, name, header):
        self.name = name
        self.header = header
        self._q = deque()
        self._fh = None
        self._owner = None
        self._lock = threading.Lock()
        CsvLog.registry.append(self)

    def add(self, row):
        if self._owner != os.getpid():
            self._open()
        self._q.append(row)

    def _open(self):
        with self._lock:
            pid = os.getpid()
            if self._owner == pid:
                return
            path = os.path.join(RUN_DIR, self.name)
            if self._owner is not None:
                # Already opened by another process: never truncate its file.
                root, ext = os.path.splitext(path)
                path = f"{root}.pid{pid}{ext}"
            self._q = deque()  # rows inherited across fork belong to the parent
            self._fh = open(path, "w", buffering=1 << 16)
            self._fh.write(self.header + "\n")
            self._owner = pid
        _ensure_flusher()

    def flush(self):
        if self._fh is None or self._owner != os.getpid():
            return
        q = self._q
        lines = []
        while True:
            try:
                row = q.popleft()
            except IndexError:
                break
            lines.append(",".join(_fmt(v) for v in row))
        if lines:
            self._fh.write("\n".join(lines) + "\n")
        self._fh.flush()


def flush_all():
    for log in CsvLog.registry:
        try:
            log.flush()
        except Exception as e:  # never let logging break the pipeline
            print(f"[latency] flush {log.name} failed: {e}", file=sys.stderr)


def _flush_loop():
    while True:
        time.sleep(0.5)
        flush_all()


def _ensure_flusher():
    pid = os.getpid()
    if CsvLog._flusher_pid == pid:
        return
    with CsvLog._flusher_lock:
        if CsvLog._flusher_pid == pid:
            return
        CsvLog._flusher_pid = pid
        threading.Thread(target=_flush_loop, name="latency-flush", daemon=True).start()


VUER_RX = CsvLog("vuer_rx.csv",
                 "etype,seq,client_ts_ms,has_client_ts,nbytes,t_rx_ns,t_rx_wall_ns,t_h0_ns,t_h1_ns")
WS_PING = CsvLog("ws_ping.csv", "ws_idx,ping_id,t_send0_ns,t_send1_ns,t_pong_ns")
VUER_SEND = CsvLog("vuer_send.csv", "t0_ns,t1_ns,etype,nbytes")
VUER_LAG = CsvLog("vuer_lag.csv", "t_ns,lag_ns")
FRAMES = CsvLog("frames.csv",
                "frame_id,pose_seq_a,pose_seq_b,cam_seq_a,cam_seq_b,"
                "t_img0_ns,t_img1_ns,t_xr0_ns,t_xr1_ns,t_read0_ns,t_read1_ns,"
                "t_ik0_ns,t_ik1_ns,t_set_ns,ik_iters,ik_success,ipopt_wall_ns")
PUBLISH = CsvLog("publish.csv", "pub_seq,frame_id,t_write0_ns,t_write1_ns,clipped,bind")

_STATUS_PATH = None


def _status(msg):
    print(f"[latency] {msg}", file=sys.stderr, flush=True)
    if _STATUS_PATH:
        with open(_STATUS_PATH, "a") as f:
            f.write(f"{wall_ns()} pid={os.getpid()} {msg}\n")


# --------------------------------------------------------------------------- shared seqlocks
# The Vuer process keeps only the latest pose in shared memory. To know which
# message a control-loop read used, each handler writes seq to `begin` before
# it updates the shared arrays and to `end` after. A reader that sees
# end(before read) == begin(after read) got one complete message.

class _Seq:
    def __init__(self):
        self.begin = Value("q", 0, lock=True)
        self.end = Value("q", 0, lock=True)
        self.count = 0  # writer-side counter; lives in the Vuer process after fork


SEQ = {}


# --------------------------------------------------------------------------- Vuer process hooks

def _patch_vuer_server(mod):
    orig_unpackb = mod.unpackb

    def unpackb(data, *args, **kwargs):
        t_mono = perf_ns()
        t_wall = wall_ns()
        out = orig_unpackb(data, *args, **kwargs)
        if type(out) is dict and "etype" in out:
            out["_lat_rx_ns"] = t_mono
            out["_lat_rx_wall_ns"] = t_wall
            out["_lat_nbytes"] = len(data)
            out["_lat_has_ts"] = 1 if out.get("ts") is not None else 0
        return out

    mod.unpackb = unpackb

    VS = mod.VuerSession
    orig_send = VS.send

    def send(self, event):
        t0 = perf_ns()
        r = orig_send(self, event)
        t1 = perf_ns()
        try:
            nbytes = len(self.uplink_queue[-1])
        except Exception:
            nbytes = -1
        VUER_SEND.add((t0, t1, getattr(event, "etype", type(event).__name__), nbytes))
        return r

    VS.send = send


def _patch_vuer_serdes(mod):
    # Vuer JPEG-encodes each video frame when televuer builds the ImageBackground,
    # inside the same event loop that handles incoming poses.
    formats = mod.IMAGE_FORMATS
    for fmt in ("jpeg", "b64jpeg"):
        orig = formats.get(fmt)
        if orig is None:
            continue

        def encode(image, *args, _orig=orig, _fmt=fmt.upper(), **kwargs):
            t0 = perf_ns()
            out = _orig(image, *args, **kwargs)
            VUER_SEND.add((t0, perf_ns(), _fmt, len(out) if hasattr(out, "__len__") else -1))
            return out

        formats[fmt] = encode


_PONG_TYPE = None
_PING_SENT = {}
_WS_IDS = {}
_LAG_STARTED = [False]
_TASKS = set()  # strong refs: asyncio only keeps weak references to tasks


def _spawn(loop, coro):
    task = loop.create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


class _ReaderTap:
    """Stands in for an aiohttp WebSocketResponse._reader. aiohttp consumes
    PONG frames inside receive() right after `await self._reader.read()`, so
    this is the only place a pong is visible. Everything else is forwarded."""

    def __init__(self, inner, ws_idx):
        self._lat_inner = inner
        self._lat_ws_idx = ws_idx

    async def read(self):
        msg = await self._lat_inner.read()
        if msg.type == _PONG_TYPE:
            _on_pong(self._lat_ws_idx, msg.data, perf_ns())
        return msg

    def __getattr__(self, name):
        return getattr(self._lat_inner, name)


def _on_pong(ws_idx, data, t_pong):
    if not isinstance(data, (bytes, bytearray)) or len(data) != 16 or data[:4] != PING_MAGIC:
        return
    _, ping_id, t0 = struct.unpack("<4sIQ", data)
    t1 = _PING_SENT.pop((ws_idx, ping_id), None)
    WS_PING.add((ws_idx, ping_id, t0, t1, t_pong))


async def _ping_loop(ws, ws_idx):
    ping_id = 0
    while not ws.closed:
        ping_id += 1
        t0 = perf_ns()
        try:
            await ws.ping(struct.pack("<4sIQ", PING_MAGIC, ping_id, t0))
        except Exception:
            break
        _PING_SENT[(ws_idx, ping_id)] = perf_ns()
        await asyncio.sleep(PING_INTERVAL_S)


async def _lag_monitor():
    probe_ns = int(LAG_PROBE_S * 1e9)
    while True:
        t0 = perf_ns()
        await asyncio.sleep(LAG_PROBE_S)
        VUER_LAG.add((t0, perf_ns() - t0 - probe_ns))


def _start_session_probes(session):
    global _PONG_TYPE
    loop = asyncio.get_running_loop()
    if not _LAG_STARTED[0]:
        _LAG_STARTED[0] = True
        _spawn(loop, _lag_monitor())
    if PING_INTERVAL_S <= 0:
        return
    try:
        ws_id = session.CURRENT_WS_ID
        if ws_id in _WS_IDS:
            return
        ws = session.socket
        ws_idx = len(_WS_IDS) + 1
        _WS_IDS[ws_id] = ws_idx
        if _PONG_TYPE is None:
            from aiohttp import WSMsgType
            _PONG_TYPE = WSMsgType.PONG
        reader = getattr(ws, "_reader", None)
        if reader is None:
            _status(f"ws {ws_idx}: no _reader on {type(ws).__name__}; ping RTT disabled")
            return
        if not isinstance(reader, _ReaderTap):
            ws._reader = _ReaderTap(reader, ws_idx)
        _spawn(loop, _ping_loop(ws, ws_idx))
        _status(f"ws {ws_idx}: ping RTT probe started (every {PING_INTERVAL_S}s)")
    except Exception as e:
        _status(f"ping probe failed to start: {e!r}")


def _wrap_handler(orig, kind):
    async def wrapped(self, event, session, fps=60):
        t_h0 = perf_ns()
        s = SEQ[kind]
        s.count += 1
        n = s.count
        s.begin.value = n
        try:
            await orig(self, event, session, fps)
        finally:
            s.end.value = n
            t_h1 = perf_ns()
            ts = getattr(event, "ts", None)
            ts_ms = int(round(ts * 1000)) if isinstance(ts, (int, float)) else None
            VUER_RX.add((getattr(event, "etype", kind), n, ts_ms,
                         getattr(event, "_lat_has_ts", -1), getattr(event, "_lat_nbytes", -1),
                         getattr(event, "_lat_rx_ns", -1), getattr(event, "_lat_rx_wall_ns", -1),
                         t_h0, t_h1))
            _start_session_probes(session)

    wrapped.__name__ = orig.__name__
    wrapped.__qualname__ = orig.__qualname__
    return wrapped


def _patch_televuer(mod):
    TV = mod.TeleVuer
    TV.on_hand_move = _wrap_handler(TV.on_hand_move, "pose")
    TV.on_controller_move = _wrap_handler(TV.on_controller_move, "pose")
    TV.on_cam_move = _wrap_handler(TV.on_cam_move, "cam")

    orig_run = TV._vuer_run

    def _vuer_run(self):
        # Runs in the forked Vuer process. TeleVuer.close() sends SIGTERM; flush
        # this process's rows first, then exit the way the signal would have.
        def _on_term(signum, frame):
            flush_all()
            os._exit(0)

        try:
            signal.signal(signal.SIGTERM, _on_term)
        except Exception as e:
            _status(f"could not install SIGTERM flush in Vuer process: {e!r}")
        _ensure_flusher()
        _status("Vuer process hooks active")
        return orig_run(self)

    TV._vuer_run = _vuer_run


# --------------------------------------------------------------------------- main-process hooks

class _FrameState:
    def __init__(self):
        self.frame_id = 0
        self.rec = None
        self.pending_img = [None, None, None, None]
        self.last_ik = None


_FS = _FrameState()
_TARGETS = OrderedDict()  # id(q_target array) -> (frame_id, array); keeps the array alive


def _emit_frame():
    rec = _FS.rec
    if rec is not None:
        FRAMES.add(tuple(rec))
        _FS.rec = None


def _patch_tv_wrapper(mod):
    W = mod.TeleVuerWrapper
    orig_get = W.get_tele_data

    def get_tele_data(self):
        pose_a = SEQ["pose"].end.value
        cam_a = SEQ["cam"].end.value
        t0 = perf_ns()
        out = orig_get(self)
        t1 = perf_ns()
        pose_b = SEQ["pose"].begin.value
        cam_b = SEQ["cam"].begin.value
        _emit_frame()  # previous iteration, if ctrl_dual_arm never ran for it
        _FS.frame_id += 1
        img = _FS.pending_img
        _FS.pending_img = [None, None, None, None]
        _FS.rec = [_FS.frame_id, pose_a, pose_b, cam_a, cam_b, img[0], img[1], img[2], img[3],
                   t0, t1, None, None, None, None, None, None]
        return out

    W.get_tele_data = get_tele_data

    orig_render = W.render_to_xr

    def render_to_xr(self, img):
        t0 = perf_ns()
        r = orig_render(self, img)
        _FS.pending_img[2] = t0
        _FS.pending_img[3] = perf_ns()
        return r

    W.render_to_xr = render_to_xr


def _patch_image_client(mod):
    IC = mod.ImageClient
    orig = IC.get_head_frame

    def get_head_frame(self, *args, **kwargs):
        t0 = perf_ns()
        r = orig(self, *args, **kwargs)
        _FS.pending_img[0] = t0
        _FS.pending_img[1] = perf_ns()
        return r

    IC.get_head_frame = get_head_frame


def _wrap_solve_ik(orig):
    def solve_ik(self, *args, **kwargs):
        t0 = perf_ns()
        out = orig(self, *args, **kwargs)
        t1 = perf_ns()
        rec = _FS.rec
        if rec is not None:
            rec[11] = t0
            rec[12] = t1
        _FS.last_ik = self
        return out

    return solve_ik


def _patch_robot_arm_ik(mod):
    n = 0
    for name in ("G1_29_ArmIK", "G1_23_ArmIK", "H1_2_ArmIK", "H1_ArmIK"):
        cls = getattr(mod, name, None)
        if cls is not None and hasattr(cls, "solve_ik"):
            cls.solve_ik = _wrap_solve_ik(cls.solve_ik)
            n += 1
    if n == 0:
        raise RuntimeError("no *_ArmIK class with solve_ik found")


def _ik_stats(rec):
    ik = _FS.last_ik
    try:
        st = ik.opti.stats()
    except Exception:
        return
    rec[14] = st.get("iter_count")
    succ = st.get("success")
    rec[15] = None if succ is None else int(bool(succ))
    tw = st.get("t_wall_total")
    rec[16] = int(tw * 1e9) if isinstance(tw, (int, float)) else None


def _wrap_ctrl_dual_arm(orig):
    def ctrl_dual_arm(self, q_target, *args, **kwargs):
        fid = _FS.frame_id
        # Register before the target becomes visible to the publisher thread.
        _TARGETS[id(q_target)] = (fid, q_target)
        while len(_TARGETS) > 256:
            _TARGETS.popitem(last=False)
        self._lat_last_target = (fid, q_target)
        # Stamp before the target becomes visible, so the publisher can never
        # write it "before" the hand-off time.
        t_set = perf_ns()
        r = orig(self, q_target, *args, **kwargs)
        rec = _FS.rec
        if rec is not None and rec[0] == fid:
            rec[13] = t_set
            _ik_stats(rec)  # after t_set, so it cannot delay the hand-off
            _emit_frame()
        return r

    return ctrl_dual_arm


def _wrap_clip(orig):
    # Runs in the publisher thread with the exact target snapshot it took under
    # ctrl_lock, before it fills the message and computes the CRC. Stamping the
    # frame id here means the original CRC already covers it.
    def clip_arm_q_target(self, target_q, velocity_limit):
        out = orig(self, target_q, velocity_limit)
        ent = _TARGETS.get(id(target_q))
        fid = ent[0] if (ent is not None and ent[1] is target_q) else 0
        seq = getattr(self, "_lat_pub_seq", 0) + 1
        self._lat_pub_seq = seq
        try:
            self.msg.reserve[0] = fid & 0xFFFFFFFF
            self.msg.reserve[1] = seq & 0xFFFFFFFF
        except Exception:
            pass
        # The "was it clipped" comparison runs after Write (see _install_write_tap)
        # so it never delays the publish stamp.
        self._lat_pending = (seq, fid, (out, target_q), 1)  # bind=1: exact
        return out

    return clip_arm_q_target


def _clipped_flag(pair):
    if not isinstance(pair, tuple):
        return pair
    try:
        import numpy as np
        out, target = pair
        return 0 if np.allclose(out, target, rtol=0.0, atol=1e-9) else 1
    except Exception:
        return -1


def _install_write_tap(ctrl):
    pub = ctrl.lowcmd_publisher
    orig_write = pub.Write

    def Write(sample, timeout=None):
        pend = getattr(ctrl, "_lat_pending", None)
        ctrl._lat_pending = None
        if pend is None:
            # --sim mode skips clip_arm_q_target: bind to the current target and
            # re-stamp + re-CRC here. Marked bind=2 (approximate).
            ent = getattr(ctrl, "_lat_last_target", None)
            fid = ent[0] if ent else 0
            seq = getattr(ctrl, "_lat_pub_seq", 0) + 1
            ctrl._lat_pub_seq = seq
            try:
                sample.reserve[0] = fid & 0xFFFFFFFF
                sample.reserve[1] = seq & 0xFFFFFFFF
                sample.crc = ctrl.crc.Crc(sample)
            except Exception:
                pass
            pend = (seq, fid, -1, 2)
        t0 = perf_ns()
        r = orig_write(sample, timeout)
        t1 = perf_ns()
        PUBLISH.add((pend[0], pend[1], t0, t1, _clipped_flag(pend[2]), pend[3]))
        return r

    pub.Write = Write


def _wrap_controller_init(orig_init):
    def __init__(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        _install_write_tap(self)
        _status(f"{type(self).__name__}: rt/lowcmd Write tap installed")

    return __init__


def _patch_robot_arm(mod):
    n = 0
    for name in ("G1_29_ArmController", "G1_23_ArmController", "H1_2_ArmController", "H1_ArmController"):
        cls = getattr(mod, name, None)
        if cls is None:
            continue
        cls.__init__ = _wrap_controller_init(cls.__init__)
        cls.ctrl_dual_arm = _wrap_ctrl_dual_arm(cls.ctrl_dual_arm)
        cls.clip_arm_q_target = _wrap_clip(cls.clip_arm_q_target)
        n += 1
    if n == 0:
        raise RuntimeError("no *_ArmController class found")


# --------------------------------------------------------------------------- post-import patching

PATCHERS = {
    "vuer.serdes": _patch_vuer_serdes,
    "vuer.server": _patch_vuer_server,
    "televuer.televuer": _patch_televuer,
    "televuer.tv_wrapper": _patch_tv_wrapper,
    "teleimager.image_client": _patch_image_client,
    "teleop.robot_control.robot_arm_ik": _patch_robot_arm_ik,
    "teleop.robot_control.robot_arm": _patch_robot_arm,
}
APPLIED = {}


def _apply(name, module):
    if name in APPLIED:
        return
    try:
        PATCHERS[name](module)
        APPLIED[name] = "ok"
        _status(f"patched {name}")
    except Exception as e:
        APPLIED[name] = f"FAILED: {e!r}"
        _status(f"FAILED to patch {name}: {e!r}")


class _PostImportFinder(importlib.abc.MetaPathFinder):
    """Finds target modules with the normal finders, then wraps the loader so
    the patch runs right after the module body executes."""

    def find_spec(self, fullname, path, target=None):
        if fullname not in PATCHERS or fullname in APPLIED:
            return None
        for finder in sys.meta_path:
            if finder is self or not hasattr(finder, "find_spec"):
                continue
            spec = finder.find_spec(fullname, path, target)
            if spec is not None:
                break
        else:
            return None
        loader = spec.loader
        if loader is None or not hasattr(loader, "exec_module"):
            return None
        orig_exec = loader.exec_module

        def exec_module(module, _orig=orig_exec, _name=fullname):
            _orig(module)
            _apply(_name, module)

        loader.exec_module = exec_module
        return spec


def _at_exit():
    flush_all()
    missing = [n for n in PATCHERS if APPLIED.get(n) != "ok"]
    if missing:
        _status(f"WARNING: hooks not applied: {missing}")


def install():
    global _STATUS_PATH
    if not RUN_DIR:
        raise SystemExit("[latency] LATENCY_RUN_DIR is not set")
    impl = time.get_clock_info("perf_counter").implementation
    if "CLOCK_MONOTONIC" not in impl:
        raise SystemExit(f"[latency] perf_counter is {impl}, expected CLOCK_MONOTONIC")
    os.makedirs(RUN_DIR, exist_ok=True)
    _STATUS_PATH = os.path.join(RUN_DIR, "hooks_status.log")
    for kind in ("pose", "cam"):
        SEQ[kind] = _Seq()
    # Flush before any fork so a child never inherits unwritten rows.
    os.register_at_fork(before=flush_all)
    sys.meta_path.insert(0, _PostImportFinder())
    for name in PATCHERS:  # already imported (not expected) -> patch now
        if name in sys.modules:
            _apply(name, sys.modules[name])
    atexit.register(_at_exit)
    _status(f"installed; run dir {RUN_DIR}; clock {impl}")


def write_meta(path, extra):
    meta = {
        "pid": os.getpid(),
        "argv": sys.argv,
        "python": sys.version,
        "t_start_mono_ns": perf_ns(),
        "t_start_wall_ns": wall_ns(),
        "perf_counter": str(time.get_clock_info("perf_counter")),
        "ping_interval_s": PING_INTERVAL_S,
        "env": {k: v for k, v in os.environ.items() if k.startswith(("LATENCY_", "UNITREE_", "MUJOCO_GL"))},
    }
    meta.update(extra)
    with open(path, "w") as f:
        json.dump(meta, f, indent=2)
