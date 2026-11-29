#!/usr/bin/env python3
"""Turn latency run logs into per-stage statistics.

    python latency/analyze.py ~/latency_runs/run1 ~/latency_runs/run2 ~/latency_runs/run3 \
        --out latency/results

For every stage: median, p95, max and sample count, pooled over the runs
given, plus per-run medians, rates and counts. Percentiles use numpy's default
linear interpolation. PC-side numbers are differences of CLOCK_MONOTONIC
stamps taken on one machine. The two headset rows are estimates (see
README "Latency breakdown" for the methods).
"""
import argparse
import csv
import glob
import os
import sys

import numpy as np

MISSING = -1
MS = 1_000_000  # ns per ms

FILES = {
    "frames": "frames.csv", "vuer_rx": "vuer_rx.csv", "publish": "publish.csv",
    "sim_rx": "sim_rx.csv", "sim_apply": "sim_apply.csv", "sim_step": "sim_step.csv",
    "ws_ping": "ws_ping.csv", "vuer_send": "vuer_send.csv", "vuer_lag": "vuer_lag.csv",
    "sim_meta": "sim_meta.csv", "fake_truth": "fake_truth.csv",
}

# (key, label, what the interval spans, is_estimate)
MAIN_STAGES = [
    ("h_oneway", "Headset -> PC, one way (clock-offset method)",
     "headset Date.now() at send -> Vuer receive loop gets the message", True),
    ("h_rtt_half", "Headset <-> PC round trip / 2 (WebSocket ping)",
     "PC sends ping on the Vuer connection -> pong read, halved", True),
    ("rx_to_shm", "Vuer: message received -> pose in shared memory",
     "receive loop gets message -> HAND_MOVE handler finished writing", False),
    ("shm_wait", "Pose waits for the 30 Hz control loop",
     "pose in shared memory -> control loop starts reading it", False),
    ("read", "Pose read + frame conversion (get_tele_data)", "", False),
    ("ik", "IK solve (solve_ik)", "", False),
    ("set_to_pub", "Hand-off -> first DDS publish (250 Hz thread)",
     "ctrl_dual_arm called -> first rt/lowcmd Write carrying this frame", False),
    ("dds", "DDS publish -> receive in simulator",
     "Write() called -> sample in the sim's command buffer (all messages)", False),
    ("rx_to_apply", "Sim receive -> ctrl written (1 kHz bridge)",
     "sample in command buffer -> bridge writes d->ctrl from it", False),
    ("apply_to_step", "ctrl written -> next physics step starts", "", False),
    ("step", "Physics step (mj_step)", "", False),
    ("e2e", "End to end on PC: pose received -> command in physics",
     "Vuer receive loop gets pose -> first mj_step using the joint command from it", False),
    ("total", "Headset send -> command in physics",
     "one-way estimate + end to end, per message", True),
]

DETAIL_STAGES = [
    ("dispatch", "Vuer: receive loop -> handler starts"),
    ("handler", "Vuer: HAND_MOVE handler (writes shared memory)"),
    ("read_to_ik", "Control loop: pose read end -> IK start"),
    ("ik_to_set", "Control loop: IK end -> ctrl_dual_arm"),
    ("write_call", "Python DDS Write() call"),
    ("image_fetch", "Control loop: head image fetch (ZMQ)"),
    ("render_to_xr", "Control loop: render_to_xr"),
    ("loop_period", "Control loop period"),
    ("vuer_jpeg", "Vuer: JPEG-encode one video frame (same event loop as poses)"),
    ("vuer_send_video", "Vuer: pack + queue one video message"),
    ("vuer_lag", "Vuer event-loop lag (10 ms probe)"),
    ("h_rtt_full", "WebSocket ping round trip (full)"),
]


# --------------------------------------------------------------------------- loading

def _column(values):
    out = []
    for v in values:
        if v in ("", "None"):
            out.append(MISSING)
            continue
        try:
            out.append(int(v))
        except ValueError:
            try:
                float(v)
            except ValueError:
                return np.array(values, dtype=object)
            return np.array([float(x) if x not in ("", "None") else np.nan for x in values])
    return np.array(out, dtype=np.int64)


def load(path):
    if not os.path.exists(path):
        return None
    with open(path, newline="") as f:
        rd = csv.reader(f)
        header = next(rd, None)
        if not header:
            return None
        rows = [r for r in rd if len(r) == len(header)]
    out = {"_n": len(rows)}
    for j, name in enumerate(header):
        out[name] = _column([r[j] for r in rows])
    return out


def subset(d, mask):
    return {k: (v[mask] if isinstance(v, np.ndarray) else v) for k, v in d.items()}


# --------------------------------------------------------------------------- clock sync

def sync_session(path):
    """Causality-only interval for theta = headset_clock - pc_clock (ns)."""
    d = load(path)
    if d is None or d["_n"] == 0:
        return None
    t1 = d["t1_ms"].astype(np.int64) * MS
    t4 = d["t4_ms"].astype(np.int64) * MS
    t2, t3 = d["t2_ns"], d["t3_ns"]
    lo = int(np.max(t1 - t2))          # request cannot arrive before it was sent
    hi = int(np.min(t4 + MS - t3))     # reply cannot arrive before it was sent (+1 ms Date.now() resolution)
    rtt = (t4 - t1) - (t3 - t2)
    label = os.path.basename(path)[len("sync_00_"):-len(".csv")]
    return {"label": label, "n": int(d["_n"]), "lo": lo, "hi": hi, "mid": (lo + hi) // 2,
            "half_ns": (hi - lo) / 2, "t_mid": int(np.median(t2)),
            "best_rtt_ns": int(rtt.min()), "median_rtt_ns": float(np.median(rtt)), "consistent": lo <= hi}


def theta_at(t, before, after):
    """theta interval at PC time t, linearly interpolated between two sessions."""
    if before is None and after is None:
        return None
    if before is None or after is None or after["t_mid"] == before["t_mid"]:
        s = before or after
        return s["lo"], s["mid"], s["hi"]
    frac = (t - before["t_mid"]) / (after["t_mid"] - before["t_mid"])
    out = []
    for k in ("lo", "mid", "hi"):
        out.append(before[k] + np.round((after[k] - before[k]) * frac).astype(np.int64))
    return tuple(out)


# --------------------------------------------------------------------------- per-run analysis

def analyze_run(run_dir, warmup_s):
    L = {k: load(os.path.join(run_dir, f)) for k, f in FILES.items()}
    S, info, notes = {}, {}, []

    fr = L["frames"]
    rx = L["vuer_rx"]
    if fr is None or fr["_n"] == 0 or rx is None:
        raise SystemExit(f"{run_dir}: frames.csv / vuer_rx.csv missing or empty")

    ok = (fr["t_ik1_ns"] != MISSING) & (fr["t_set_ns"] != MISSING)
    pose = subset(rx, np.isin(rx["etype"], ["HAND_MOVE", "CONTROLLER_MOVE"]))
    cam = subset(rx, rx["etype"] == "CAMERA_MOVE")
    if not ok.any() or pose["_n"] == 0:
        raise SystemExit(f"{run_dir}: no control-loop frames with IK, or no pose messages")
    pose["_n"] = int(len(pose["seq"]))

    # Window: from warmup_s after the first control-loop frame (pressing r) until
    # the last frame that could still see a new pose (the operator leaves VR
    # before pressing q). The warm-up is excluded from every stage and reported.
    t_first = int(fr["t_read0_ns"][ok].min())
    first = np.flatnonzero(ok & (fr["t_read0_ns"] == t_first))[0]
    info["first_ik_ms"] = float(fr["t_ik1_ns"][first] - fr["t_ik0_ns"][first]) / MS
    w0 = t_first + int(warmup_s * 1e9)
    w1 = int(min(fr["t_set_ns"][ok].max(), pose["t_h1_ns"].max() + 50 * MS))
    if w1 <= w0:
        raise SystemExit(f"{run_dir}: run shorter than the {warmup_s}s warm-up")
    dur_s = (w1 - w0) / 1e9
    info["window_s"] = dur_s
    info["warmup_frames"] = int((ok & (fr["t_read0_ns"] < w0)).sum())
    fin = ok & (fr["t_read0_ns"] >= w0) & (fr["t_read0_ns"] <= w1)
    fidx = np.flatnonzero(fin)

    # ---- pose bookkeeping: which message did each frame read?
    pose_row = {int(s): j for j, s in enumerate(pose["seq"])}
    # First reader of each pose is decided over all frames (warm-up included),
    # then only poses whose first reader is inside the window are kept.
    first_all, dup, torn = {}, 0, 0
    torn_ranges = []
    for i in np.flatnonzero(ok)[np.argsort(fr["frame_id"][ok], kind="stable")]:
        a, b = int(fr["pose_seq_a"][i]), int(fr["pose_seq_b"][i])
        if a != b:
            if fin[i]:
                torn += 1
                torn_ranges.append((a, b))
            continue
        if a <= 0:
            continue
        if a in first_all:
            dup += int(fin[i])
        else:
            first_all[a] = i
    first_consumer = {s: i for s, i in first_all.items() if fin[i]}
    p_in = (pose["t_h1_ns"] >= w0) & (pose["t_h1_ns"] <= w1 - 100 * MS)
    dropped = 0
    for s in pose["seq"][p_in]:
        s = int(s)
        if s not in first_all and not any(a <= s <= b for a, b in torn_ranges):
            dropped += 1
    info.update(frames=int(fin.sum()), pose_msgs=int(p_in.sum()), consumed=len(first_consumer),
                reread_frames=dup, torn_reads=torn, never_read=dropped)

    # ---- Vuer process
    pin = (pose["t_h1_ns"] >= w0) & (pose["t_h1_ns"] <= w1) & (pose["t_rx_ns"] > 0)
    S["rx_to_shm"] = pose["t_h1_ns"][pin] - pose["t_rx_ns"][pin]
    S["dispatch"] = pose["t_h0_ns"][pin] - pose["t_rx_ns"][pin]
    S["handler"] = pose["t_h1_ns"][pin] - pose["t_h0_ns"][pin]

    # ---- control loop
    S["shm_wait"] = np.array([fr["t_read0_ns"][i] - pose["t_h1_ns"][pose_row[s]]
                              for s, i in first_consumer.items() if s in pose_row], dtype=np.int64)
    S["read"] = fr["t_read1_ns"][fin] - fr["t_read0_ns"][fin]
    S["read_to_ik"] = fr["t_ik0_ns"][fin] - fr["t_read1_ns"][fin]
    S["ik"] = fr["t_ik1_ns"][fin] - fr["t_ik0_ns"][fin]
    S["ik_to_set"] = fr["t_set_ns"][fin] - fr["t_ik1_ns"][fin]
    S["loop_period"] = np.diff(fr["t_read0_ns"][fin])
    img = fin & (fr["t_img0_ns"] != MISSING)
    S["image_fetch"] = fr["t_img1_ns"][img] - fr["t_img0_ns"][img]
    xr = fin & (fr["t_xr0_ns"] != MISSING)
    S["render_to_xr"] = fr["t_xr1_ns"][xr] - fr["t_xr0_ns"][xr]
    it = fr["ik_iters"][fin]
    sc = fr["ik_success"][fin]
    info["ik_iters_median"] = float(np.median(it[it != MISSING])) if (it != MISSING).any() else None
    info["ik_success_pct"] = float(100 * np.mean(sc[sc != MISSING])) if (sc != MISSING).any() else None

    # ---- publisher thread / DDS
    pub = L["publish"]
    first_pub = {}
    if pub is not None and pub["_n"]:
        for k in np.argsort(pub["t_write0_ns"], kind="stable"):
            fid = int(pub["frame_id"][k])
            if fid > 0 and fid not in first_pub:
                first_pub[fid] = k
        S["set_to_pub"] = np.array([pub["t_write0_ns"][first_pub[int(fr["frame_id"][i])]] - fr["t_set_ns"][i]
                                    for i in fidx if int(fr["frame_id"][i]) in first_pub], dtype=np.int64)
        pw = (pub["t_write0_ns"] >= w0) & (pub["t_write0_ns"] <= w1)
        S["write_call"] = pub["t_write1_ns"][pw] - pub["t_write0_ns"][pw]
        info["publishes"] = int(pw.sum())
        cl = pub["clipped"][pw]
        info["clipped_pct"] = float(100 * np.mean(cl[cl >= 0])) if (cl >= 0).any() else None
        if (pub["bind"][pw] == 2).any():
            notes.append("some publishes were bound to frames approximately (--sim mode)")
    else:
        notes.append("publish.csv missing")

    srx, sap, stp = L["sim_rx"], L["sim_apply"], L["sim_step"]
    rx_by_seq = {}
    if srx is not None and srx["_n"]:
        for s, t in zip(srx["pub_seq"], srx["t_rx_ns"]):
            rx_by_seq.setdefault(int(s), int(t))
    if pub is not None and pub["_n"] and rx_by_seq:
        pw = np.flatnonzero((pub["t_write0_ns"] >= w0) & (pub["t_write0_ns"] <= w1))
        d, lost = [], 0
        for k in pw:
            t = rx_by_seq.get(int(pub["pub_seq"][k]))
            if t is None:
                lost += 1
            else:
                d.append(t - pub["t_write0_ns"][k])
        S["dds"] = np.array(d, dtype=np.int64)
        info["dds_not_received"] = lost
    else:
        notes.append("no simulator receive log: DDS rows not measured")

    first_apply = {}
    if sap is not None and sap["_n"] and stp is not None and stp["_n"]:
        st0 = stp["t_start_ns"]
        order = np.argsort(st0, kind="stable")
        st0s = st0[order]
        aw = (sap["t_apply_ns"] >= w0) & (sap["t_apply_ns"] <= w1)
        S["rx_to_apply"] = np.array([t - rx_by_seq[int(s)] for s, t in zip(sap["pub_seq"][aw], sap["t_apply_ns"][aw])
                                     if int(s) in rx_by_seq], dtype=np.int64)
        k = np.searchsorted(st0s, sap["t_apply_ns"][aw], side="left")
        valid = k < len(st0s)
        S["apply_to_step"] = st0s[k[valid]] - sap["t_apply_ns"][aw][valid]
        for fid, t in zip(sap["frame_id"], sap["t_apply_ns"]):
            fid = int(fid)
            if fid > 0 and (fid not in first_apply or t < first_apply[fid]):
                first_apply[fid] = int(t)
        sw = (stp["t_start_ns"] >= w0) & (stp["t_start_ns"] <= w1)
        S["step"] = stp["t_end_ns"][sw] - stp["t_start_ns"][sw]
        info["steps"] = int(sw.sum())
        if sw.sum() > 1:
            simt = stp["sim_time_ns"][sw]
            wall = stp["t_start_ns"][sw]
            info["sim_realtime_factor"] = float((simt.max() - simt.min()) / (wall.max() - wall.min()))

        # End to end: per pose, first frame that read it -> first apply of that frame -> next step.
        e2e = {}
        for s, i in first_consumer.items():
            fid = int(fr["frame_id"][i])
            if s not in pose_row or fid not in first_apply:
                continue
            kk = np.searchsorted(st0s, first_apply[fid], side="left")
            if kk < len(st0s):
                e2e[s] = int(st0s[kk] - pose["t_rx_ns"][pose_row[s]])
        S["e2e"] = np.array(list(e2e.values()), dtype=np.int64)
    else:
        notes.append("no simulator apply/step logs: sim rows and end-to-end not measured")
        e2e = {}

    meta = L["sim_meta"]
    if meta is not None and meta["_n"]:
        info["sim_timestep_ms"] = float(meta["timestep_s"][0]) * 1e3
        info["sim_busywait"] = int(meta["busywait"][0])

    # ---- Vuer event loop and video
    vs = L["vuer_send"]
    if vs is not None and vs["_n"]:
        inw = (vs["t0_ns"] >= w0) & (vs["t0_ns"] <= w1)
        jp = inw & np.isin(vs["etype"], ["JPEG", "B64JPEG"])
        S["vuer_jpeg"] = vs["t1_ns"][jp] - vs["t0_ns"][jp]
        vw = inw & ~np.isin(vs["etype"], ["JPEG", "B64JPEG"]) & (vs["nbytes"] > 20000)
        S["vuer_send_video"] = vs["t1_ns"][vw] - vs["t0_ns"][vw]
        info["video_frames_sent"] = int(vw.sum())
    lag = L["vuer_lag"]
    if lag is not None and lag["_n"]:
        lw = (lag["t_ns"] >= w0) & (lag["t_ns"] <= w1)
        S["vuer_lag"] = lag["lag_ns"][lw]

    # ---- headset estimates
    pg = L["ws_ping"]
    if pg is not None and pg["_n"]:
        gw = (pg["t_send0_ns"] >= w0) & (pg["t_send0_ns"] <= w1)
        rtt = pg["t_pong_ns"][gw] - pg["t_send0_ns"][gw]
        S["h_rtt_full"] = rtt
        S["h_rtt_half"] = rtt // 2
    else:
        notes.append("no WebSocket ping log: round-trip estimate not available")

    sessions = [s for s in (sync_session(p) for p in sorted(glob.glob(os.path.join(run_dir, "sync_*.csv")))) if s]
    info["sync_sessions"] = sessions
    before = [s for s in sessions if s["t_mid"] <= w0]
    after = [s for s in sessions if s["t_mid"] >= w1]
    sb = before[-1] if before else None
    sa = after[0] if after else None
    if sb is None and sa is None and sessions:
        sb = sessions[0]
        notes.append("clock sync was not run before/after the window; using the nearest session")
    if sb is None or sa is None:
        notes.append("clock-offset drift not measured (needs one sync before and one after)")
    if sb or sa:
        ok_ts = pin & (pose["has_client_ts"] == 1) & (pose["client_ts_ms"] > 0)
        t_rx = pose["t_rx_ns"][ok_ts]
        ts_ns = pose["client_ts_ms"][ok_ts].astype(np.int64) * MS
        lo, mid, hi = theta_at(t_rx, sb, sa)
        one_way = (t_rx - ts_ns - MS // 2) + mid
        S["h_oneway"] = one_way
        info["oneway_bound_lo"] = (t_rx - ts_ns - MS) + lo   # rigorous bounds per message
        info["oneway_bound_hi"] = (t_rx - ts_ns) + hi
        info["theta_half_ms"] = max(s["half_ns"] for s in (sb, sa) if s) / 1e6
        if sb and sa:
            info["theta_drift_ms"] = (sa["mid"] - sb["mid"]) / 1e6
        ow = dict(zip((int(s) for s in pose["seq"][ok_ts]), one_way))
        S["total"] = np.array([ow[s] + v for s, v in e2e.items() if s in ow], dtype=np.int64)
        if pose["_n"] and not (pose["has_client_ts"] == 1).any():
            notes.append("client messages carried no timestamp: one-way estimate unavailable")
    else:
        notes.append("no clock-sync session: one-way estimate not available")

    truth = L["fake_truth"]
    if truth is not None and truth["_n"] and sessions:
        checks = []
        for s in sessions:
            row = [i for i, lab in enumerate(truth["label"]) if lab == s["label"]]
            if row:
                tmin, tmax = int(truth["theta_true_ns_min"][row[0]]), int(truth["theta_true_ns_max"][row[0]])
                checks.append(f"{s['label']}: truth [{tmin}, {tmax}] vs estimate [{s['lo']}, {s['hi']}] -> "
                              f"{'CONTAINED' if (s['lo'] <= tmax and tmin <= s['hi']) else 'OUTSIDE'}")
        info["fake_truth_check"] = checks

    # ---- rates (Hz) inside the window
    info["rate_pose_rx"] = int(((pose["t_rx_ns"] >= w0) & (pose["t_rx_ns"] <= w1)).sum()) / dur_s
    info["rate_cam_rx"] = int(((cam["t_rx_ns"] >= w0) & (cam["t_rx_ns"] <= w1)).sum()) / dur_s if cam["_n"] else 0.0
    info["rate_loop"] = info["frames"] / dur_s
    if "publishes" in info:
        info["rate_publish"] = info["publishes"] / dur_s
    if "steps" in info:
        info["rate_steps"] = info["steps"] / dur_s
    if "video_frames_sent" in info:
        info["rate_video"] = info["video_frames_sent"] / dur_s
    info["notes"] = notes
    return S, info


# --------------------------------------------------------------------------- reporting

def stats(x):
    x = np.asarray(x, dtype=np.float64)
    if x.size == 0:
        return None
    return {"median": float(np.median(x)), "p95": float(np.percentile(x, 95)),
            "max": float(np.max(x)), "n": int(x.size)}


def fmt_ms(ns):
    if ns is None:
        return "-"
    ms = ns / 1e6
    a = abs(ms)
    return f"{ms:.0f}" if a >= 100 else f"{ms:.1f}" if a >= 10 else f"{ms:.2f}" if a >= 1 else f"{ms:.3f}"


def report(results, labels):
    pooled = {}
    for S, _ in results:
        for k, v in S.items():
            pooled.setdefault(k, []).append(np.asarray(v))
    pooled = {k: np.concatenate(v) for k, v in pooled.items()}

    out = [f"Runs: {', '.join(labels)}. Times in ms. Pooled over all runs.", "",
           "| Stage | Median | p95 | Max | n |", "|---|---:|---:|---:|---:|"]
    rows_csv = []
    for key, label, _, est in MAIN_STAGES:
        st = stats(pooled.get(key, []))
        name = label + (" **(estimate)**" if est else "")
        if st is None:
            out.append(f"| {name} | not measured | | | 0 |")
            continue
        out.append(f"| {name} | {fmt_ms(st['median'])} | {fmt_ms(st['p95'])} | {fmt_ms(st['max'])} | {st['n']} |")
        rows_csv.append(("pooled", key, st))

    out += ["", "Detail:", "", "| Measurement | Median | p95 | Max | n |", "|---|---:|---:|---:|---:|"]
    for key, label in DETAIL_STAGES:
        st = stats(pooled.get(key, []))
        if st is not None:
            out.append(f"| {label} | {fmt_ms(st['median'])} | {fmt_ms(st['p95'])} | {fmt_ms(st['max'])} | {st['n']} |")
            rows_csv.append(("pooled", key, st))

    keys = ["e2e", "ik", "dds", "step", "shm_wait", "h_oneway", "h_rtt_half"]
    out += ["", "Per-run medians (ms):", "",
            "| Run | " + " | ".join(keys) + " |", "|---|" + "---:|" * len(keys)]
    for (S, _), lab in zip(results, labels):
        cells = []
        for k in keys:
            st = stats(S.get(k, []))
            cells.append(fmt_ms(st["median"]) if st else "-")
            if st:
                rows_csv.append((lab, k, st))
        out.append(f"| {lab} | " + " | ".join(cells) + " |")

    rate_keys = [("rate_pose_rx", "pose messages received"), ("rate_cam_rx", "CAMERA_MOVE received"),
                 ("rate_loop", "control loop"), ("rate_publish", "rt/lowcmd publishes"),
                 ("rate_steps", "physics steps"), ("rate_video", "video frames sent to headset")]
    out += ["", "Rates (Hz):", "", "| Stream | " + " | ".join(labels) + " |", "|---|" + "---:|" * len(labels)]
    for k, lab in rate_keys:
        out.append(f"| {lab} | " + " | ".join(f"{i.get(k, 0):.1f}" for _, i in results) + " |")

    count_keys = [("window_s", "analysis window (s)"), ("warmup_frames", "warm-up frames excluded"),
                  ("first_ik_ms", "first IK solve after start (ms)"), ("frames", "control-loop frames"),
                  ("pose_msgs", "pose messages in window"), ("consumed", "poses used by a frame"),
                  ("reread_frames", "frames that re-read an old pose"), ("never_read", "poses never read"),
                  ("torn_reads", "frames that read during a pose write"), ("dds_not_received", "publishes not received by sim"),
                  ("ik_success_pct", "IK success (%)"), ("ik_iters_median", "IK iterations (median)"),
                  ("clipped_pct", "publishes velocity-clipped (%)"), ("sim_timestep_ms", "sim timestep (ms)"),
                  ("sim_realtime_factor", "sim real-time factor"), ("theta_half_ms", "clock offset +/- (ms)"),
                  ("theta_drift_ms", "clock drift over run (ms)")]
    out += ["", "Counts and checks:", "", "| Item | " + " | ".join(labels) + " |", "|---|" + "---:|" * len(labels)]
    for k, lab in count_keys:
        cells = []
        for _, i in results:
            v = i.get(k)
            cells.append("-" if v is None else (f"{v:.2f}" if isinstance(v, float) else str(v)))
        out.append(f"| {lab} | " + " | ".join(cells) + " |")

    for (_, i), lab in zip(results, labels):
        for s in i.get("sync_sessions", []):
            out.append(f"- {lab} sync '{s['label']}': {s['n']} exchanges, best RTT {s['best_rtt_ns'] / 1e6:.2f} ms, "
                       f"offset known to +/- {s['half_ns'] / 1e6:.2f} ms{'' if s['consistent'] else ' (INCONSISTENT)'}")
        for c in i.get("fake_truth_check", []):
            out.append(f"- {lab} fake-headset truth check: {c}")
        for n in i.get("notes", []):
            out.append(f"- {lab}: {n}")
    return "\n".join(out) + "\n", rows_csv


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--out", help="directory for latency_summary.md and latency_stats.csv")
    ap.add_argument("--warmup-s", type=float, default=1.0,
                    help="seconds after pressing r excluded from all stages (reported)")
    args = ap.parse_args()
    labels = [os.path.basename(os.path.normpath(r)) for r in args.runs]
    results = [analyze_run(r, args.warmup_s) for r in args.runs]
    md, rows = report(results, labels)
    md = md.replace("Pooled over all runs.",
                    f"Pooled over all runs. First {args.warmup_s:g} s after pressing r excluded as warm-up.", 1)
    print(md)
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "latency_summary.md"), "w") as f:
            f.write(md)
        with open(os.path.join(args.out, "latency_stats.csv"), "w") as f:
            f.write("scope,stage,median_ms,p95_ms,max_ms,n\n")
            for scope, key, st in rows:
                f.write(f"{scope},{key},{st['median'] / 1e6:.4f},{st['p95'] / 1e6:.4f},{st['max'] / 1e6:.4f},{st['n']}\n")
        print(f"wrote {args.out}/latency_summary.md and latency_stats.csv", file=sys.stderr)


if __name__ == "__main__":
    main()
