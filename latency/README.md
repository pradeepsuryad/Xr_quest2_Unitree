# Latency measurement tooling

Per-stage latency of the teleop pipeline: Quest 2 → Vuer (WebSocket) → IK → DDS → MuJoCo.
Unitree's code is not edited:

- **Python side:** `teleop_instrumented.py` runs the unmodified `teleop_hand_and_arm.py`. `lat_hooks.py` wraps functions in memory right after the script imports them.
- **Simulator:** `patches/unitree_mujoco_latency.patch` is applied in a separate git worktree (`~/unitree_teleop/unitree_mujoco_latency`, branch `latency-measurement`) with its own build. The normal `unitree_mujoco` checkout and binary are untouched.

All PC-side timestamps are `CLOCK_MONOTONIC`, from Python `time.perf_counter_ns()` and C++ `clock_gettime`. They are shared by every process on the machine, so differences between processes are valid. The headset has its own clock, so the headset → PC hop is reported as an estimate (see below).

## One-time setup (inside WSL)

```bash
cd /mnt/c/Users/<YOUR_USERNAME>/Downloads/Xr_quest2_Unitree   # this repo
bash latency/setup_sim_worktree.sh      # worktree + patch + build
```

## One measurement run

Three terminals in WSL, each from the repo root. Each run gets a new name (`run1`, `run2`, ...).

| Terminal | Command | Replaces |
|---|---|---|
| T1 | `bash latency/run_sim.sh run1` | `t1.sh` |
| T3 | `bash scripts/t3.sh` | (unchanged) |
| T2 | `bash latency/run_teleop.sh run1` (add `--input controller` for controllers) | `t2.sh` |

On the headset:
1. Open `https://<PC_IP>:8013` and press **Sync BEFORE run**.
2. Open `https://<PC_IP>:8012/?ws=wss://<PC_IP>:8012` and enter VR. The `?ws=` part is required: without it, Vuer 0.1.6 connects to port 443 and you only see pass-through.
3. Press `r` in T2 and move both arms for about 2 minutes.
4. Exit VR, go back to the `:8013` tab and press **Sync AFTER run**.
5. Press `q` in T2, then stop T1 and T3.

`run_teleop.sh` prints the exact URLs. On the 8013 page:
- **Test robot connection** checks that the headset can open the WebSocket to Vuer.
- **Open robot view (VR)** opens the Vuer address with the `?ws=` part filled in, so nothing needs typing.

**Firewall:** port 8013 must be allowed inbound in both the Windows firewall and the WSL (Hyper-V) firewall, the way port 8012 already is. Otherwise the 8013 page never loads on the Quest. For the 2026-11-29 runs these rules were added temporarily and removed afterwards:
- Windows firewall: `New-NetFirewallRule -Name Latency-Sync-8013-Inbound -Direction Inbound -Protocol TCP -LocalPort 8013 -Action Allow -RemoteAddress LocalSubnet`
- WSL firewall: `New-NetFirewallHyperVRule -Name WSL-Port-8013-Inbound -Direction Inbound -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 8013 -Action Allow`

Both need an admin PowerShell.

Logs land in `~/latency_runs/<run_name>/`. Hardware/software is recorded automatically in `env/`.

## Analysis

```bash
conda activate unitree_xr
python latency/analyze.py ~/latency_runs/run1 ~/latency_runs/run2 ~/latency_runs/run3 --out latency/results
```

It prints and saves `latency_summary.md` and `latency_stats.csv`. Each stage gets median, p95, max and n, pooled over the runs given, plus per-run medians, rates and counts. The first second after pressing `r` is excluded as warm-up (`--warmup-s`); the first IK solve time is reported separately.

## What is timed

| Stamp | Where | Process |
|---|---|---|
| T0 | Vuer receive loop gets the message (`vuer.server.unpackb` wrapper) | Vuer |
| T1/T2 | start/end of `TeleVuer.on_hand_move` / `on_controller_move` | Vuer |
| T3 | start/end of `TeleVuerWrapper.get_tele_data` | main |
| T4/T5 | start/end of `*_ArmIK.solve_ik` | main |
| T6 | `ctrl_dual_arm` called (hand-off to the 250 Hz publisher thread) | main |
| T7 | `rt/lowcmd` `Write()` call | publisher thread |
| T8 | sample lands in the simulator's command buffer (its own subscriber) | simulator |
| T9 | bridge (1 kHz) first writes `d->ctrl` from that sample | simulator |
| T10/T11 | start/end of every `mj_step` | simulator |

How a single hand movement is traced across processes:
- **Pose message:** a sequence number is published through a seqlock next to Vuer's shared memory. The control loop then knows exactly which message it read, and whether it read during a write; those reads are counted and left out of per-pose stages.
- **Control-loop frame:** each frame's id goes into `LowCmd_.reserve[0]` and a per-message publish counter into `reserve[1]`, both before the CRC is computed. The simulator reads them back.

**Headset → PC (estimates, two methods)**
- **Round trip / 2:** the Vuer process sends a WebSocket ping every 250 ms on the headset's own connection, the browser answers automatically, and half the round trip is reported. This assumes equal delay both ways and includes PC-side queueing behind outgoing video frames.
- **Clock offset:** the `:8013` page runs 200 NTP-style exchanges before and after each run. Causality alone bounds the offset (a message cannot arrive before it was sent), with 1 ms widening for `Date.now()` resolution. The offset is interpolated linearly between the two syncs and applied to each message's `ts` (the headset's `Date.now()` at send). The reported ± is the width of that bound.

## Checks

- `bash latency/validate.sh [name] [seconds] [hand|controller]` runs everything with `fake_headset.py` in place of the Quest. The fake headset's clock offset is known, so this also checks that the clock-offset method recovers it. Its numbers are for checking the tooling only.
- `python latency/bench_hooks.py` (run from `xr_teleoperate/teleop`) measures what the hooks themselves cost.

## Files

| File | Purpose |
|---|---|
| `lat_hooks.py`, `teleop_instrumented.py` | Python hooks and launcher |
| `sync_server.py` | clock-sync page and server (port 8013) |
| `analyze.py` | logs → tables |
| `run_sim.sh`, `run_teleop.sh`, `collect_env.sh`, `collect_env_windows.ps1` | session scripts |
| `setup_sim_worktree.sh`, `patches/unitree_mujoco_latency.patch` | instrumented simulator |
| `validate.sh`, `fake_headset.py`, `ipc_cmd.py`, `bench_hooks.py` | checks (not used for reported numbers) |
