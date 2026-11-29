# Unitree XR Teleoperate — Windows WSL2 Setup

Control a **Unitree G1 / H1 humanoid robot** in a MuJoCo physics simulation using a **Meta Quest 2** VR headset. Move your hands — the robot mirrors you in real time.

Built on top of [unitree_mujoco](https://github.com/unitreerobotics/unitree_mujoco), [xr_teleoperate](https://github.com/unitreerobotics/xr_teleoperate), [televuer](https://github.com/unitreerobotics/televuer), and [unitree_sdk2](https://github.com/unitreerobotics/unitree_sdk2).

---

## How it works

```
Quest 2 (hand tracking via WebXR)
    │  WiFi → HTTPS + secure WebSocket (WSS)
    ▼
televuer  ──►  xr_teleoperate (IK solver)  ──►  unitree_mujoco (physics sim)
               pinocchio + CasADi                 G1 robot moves
```

1. **televuer** — serves a WebXR page to the Quest 2 browser. Hand poses come back over a secure WebSocket at 30 Hz, and the robot's camera view goes to the headset over the same connection. WebRTC is not used in this setup.
2. **xr_teleoperate** — solves inverse kinematics (CasADi + IPOPT) at 30 Hz to convert hand poses into 14 arm joint angles
3. **unitree_sdk2** — DDS communication layer between control node and simulator
4. **unitree_mujoco** — C++ real-time physics simulation of the G1 robot

---

## Requirements

- Windows 11 (build 22000+)
- Meta Quest 2 on the same local WiFi as your PC
- ~15 GB free disk space

---

## Setup

> **All bash scripts run inside Ubuntu WSL2. The PowerShell script runs in Windows PowerShell (Admin).**
>
> Replace `<YOUR_USERNAME>` with your Windows username in paths where shown.

### Step 1 — Configure WSL2 (PowerShell as Administrator)

```powershell
Set-ExecutionPolicy -Scope Process Bypass
& "C:\Users\<YOUR_USERNAME>\Downloads\Xr_quest2_Unitree\setup\1_setup_wsl2.ps1"
```

Opens WSL2 with mirrored networking (Quest 2 can reach WSL2 directly) and opens firewall port 8012.

### Step 2 — Install system dependencies (Ubuntu)

```bash
bash /mnt/c/Users/<YOUR_USERNAME>/Downloads/Xr_quest2_Unitree/setup/2_install_deps.sh
```

Installs build tools, C++ libraries, OpenSSL, and Miniconda.

### Step 3 — Clone all repositories (Ubuntu)

```bash
bash /mnt/c/Users/<YOUR_USERNAME>/Downloads/Xr_quest2_Unitree/setup/3_clone_repos.sh
```

Clones unitree_sdk2, unitree_mujoco, televuer, and xr_teleoperate into `~/unitree_teleop/`.

### Step 4 — Build C++ simulator (Ubuntu, ~10 min)

```bash
bash /mnt/c/Users/<YOUR_USERNAME>/Downloads/Xr_quest2_Unitree/setup/4_build_cpp.sh
```

Downloads MuJoCo 3.3.6, builds unitree_sdk2 and the unitree_mujoco C++ simulator.

### Step 5 — Set up Python environment (Ubuntu, ~5 min)

```bash
source ~/miniconda3/etc/profile.d/conda.sh
bash /mnt/c/Users/<YOUR_USERNAME>/Downloads/Xr_quest2_Unitree/setup/5_setup_python_env.sh
```

Creates a `unitree_xr` conda environment (Python 3.10) and installs all Python dependencies.

### Step 6 — Generate SSL certificates (Ubuntu)

```bash
bash /mnt/c/Users/<YOUR_USERNAME>/Downloads/Xr_quest2_Unitree/setup/6_generate_ssl.sh
```

Generates self-signed SSL certs (required for Quest 2 WebXR). Prints your PC's IP and the URL to open on the Quest 2.

### Step 7 — Install CA certificate on Quest 2

1. Copy the CA cert to Windows:
   ```bash
   cp ~/.config/televuer/certs/ca.crt /mnt/c/Users/<YOUR_USERNAME>/Downloads/Xr_quest2_Unitree/unitree_xr_ca.crt
   ```
2. Serve it temporarily:
   ```bash
   python3 -m http.server 8080 --directory /mnt/c/Users/<YOUR_USERNAME>/Downloads/Xr_quest2_Unitree/
   ```
3. On the Quest 2 browser, go to `http://<YOUR_PC_IP>:8080/unitree_xr_ca.crt` and install it.

---

## Running

Open **two Ubuntu terminals**.

**Terminal 1 — Physics simulator:**
```bash
bash /mnt/c/Users/<YOUR_USERNAME>/Downloads/Xr_quest2_Unitree/scripts/launch_sim.sh g1
```

**Terminal 2 — Teleoperation node:**
```bash
bash /mnt/c/Users/<YOUR_USERNAME>/Downloads/Xr_quest2_Unitree/scripts/launch_teleop.sh
```

**Quest 2:** Open Meta Quest Browser → `https://<YOUR_PC_IP>:8012/?ws=wss://<YOUR_PC_IP>:8012` → click **Enter VR**.

The `?ws=` part is required. Without it the page never connects to the PC, and you see only pass-through or an empty grid.

Once in VR, press **`r`** in Terminal 2 to start tracking.

---

## Launch options

```bash
# launch_sim.sh
bash scripts/launch_sim.sh g1     # G1 humanoid (default)
bash scripts/launch_sim.sh h1     # H1 humanoid
bash scripts/launch_sim.sh go2    # Go2 quadruped

# launch_teleop.sh
bash scripts/launch_teleop.sh                                          # defaults
bash scripts/launch_teleop.sh --robot h1 --arm H1_2 --ee none --mode ego
```

| Argument | Options | Default |
|----------|---------|---------|
| `--robot` | `g1`, `h1` | `g1` |
| `--arm` | `G1_29`, `G1_23`, `H1_2`, `H1` | `G1_29` |
| `--ee` | `dex3`, `dex1`, `none` | `dex3` |
| `--mode` | `immersive`, `pass-through`, `ego` | `immersive` |

---

## Controls (once tracking starts)

| Input | Action |
|-------|--------|
| Move hands in space | Robot arms follow |
| Pinch (index + thumb) | Close dexterous hand |
| Keyboard `r` | Start tracking |
| Keyboard `q` | Stop and exit |
| Keyboard `s` | Toggle data recording |

---

## Latency breakdown

Measured on 2026-11-29 with the setup listed under [Hardware and software](#hardware-and-software): 3 runs of two-arm hand-tracking teleoperation, 143–160 s each. Every number below comes from timestamps logged during those runs. The rows marked *estimate* cross between the headset's clock and the PC's clock; the method is described below. Full output: [latency/results/latency_summary.md](latency/results/latency_summary.md). Tooling: [latency/README.md](latency/README.md).

**Pipeline as measured.** The Vuer web app on the Quest sends hand poses over a secure **WebSocket** at 30 Hz. WebRTC is disabled in this setup, so it is not part of this path. The steps on the PC:
1. Vuer's server process writes the latest pose to shared memory.
2. A 30 Hz control loop reads it, converts frames and solves IK (CasADi/IPOPT + pinocchio).
3. It hands the joint target to a 250 Hz publisher thread.
4. The target goes out over DDS (`rt/lowcmd`).
5. The simulator's 1 kHz bridge thread writes MuJoCo `ctrl`.
6. The physics thread steps every 2 ms.

### Results (ms, pooled over the 3 runs)

| Stage | Median | p95 | Max | n |
|---|---:|---:|---:|---:|
| Headset → PC, one way (clock-offset method) — *estimate* | 13.2 | 70.6 | 371 | 13246 |
| Headset ↔ PC round trip ÷ 2 (WebSocket ping) — *estimate* | 15.3 | 62.2 | 194 | 1805 |
| Vuer: message received → pose in shared memory | 0.259 | 0.460 | 120 | 13246 |
| Pose waits for the 30 Hz control loop to read it | 14.6 | 31.4 | 45.9 | 9237 |
| Pose read + frame conversion (`get_tele_data`) | 0.375 | 0.641 | 11.1 | 13214 |
| IK solve (`solve_ik`) | 6.61 | 14.6 | 85.8 | 13214 |
| Hand-off → first DDS publish (250 Hz thread) | 2.58 | 5.54 | 78.1 | 13211 |
| DDS publish → receive in simulator | 0.463 | 2.57 | 23.1 | 86219 |
| Simulator receive → `ctrl` written (1 kHz bridge) | 0.514 | 1.07 | 14.6 | 83573 |
| `ctrl` written → next physics step starts | 1.03 | 2.50 | 26.3 | 83573 |
| Physics step (`mj_step`) | 0.232 | 0.422 | 17.6 | 225822 |
| **End to end on PC: pose received → joint command in physics** | **28.3** | **46.1** | **100** | **9234** |
| Headset send → joint command in physics — *estimate* | 41.3 | 64.4 | 145 | 9232 |

**How the stages relate**
- Stage medians do not add up to the end-to-end median, because medians are not additive.
- The pose-level rows count each hand pose once, at the first control-loop frame that read it.
- The DDS and simulator rows count every published message; each frame's target is re-sent about 6 times.

**Per run (medians, ms)**

| Run | End to end | IK | DDS | Physics step | Pose wait | One way (*est.*) | Round trip ÷ 2 (*est.*) |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | 28.0 | 6.18 | 0.459 | 0.222 | 14.7 | 19.7 | 28.7 |
| 2 | 28.6 | 6.97 | 0.468 | 0.238 | 14.7 | 10.4 | 11.0 |
| 3 | 28.4 | 6.77 | 0.463 | 0.238 | 14.5 | 10.7 | 10.7 |

**Rates and counts**

| | Run 1 | Run 2 | Run 3 |
|---|---:|---:|---:|
| Hand pose messages received (Hz) | 29.3 | 29.7 | 29.0 |
| Control loop (Hz) | 29.3 | 29.3 | 29.2 |
| DDS publishes (Hz) | 193.9 | 189.8 | 188.7 |
| Physics steps (Hz); real-time factor | 500.0; 1.00 | 500.0; 1.00 | 500.0; 1.00 |
| Video frames sent to headset (Hz) | 26.9 | 26.4 | 24.6 |
| Analysis window (s) | 160.3 | 148.1 | 143.3 |
| Hand poses never read by the control loop | 1712 of 4703 | 1024 of 4390 | 977 of 4150 |
| DDS publishes not received by the simulator | 0 | 0 | 0 |
| IK solves that succeeded | 100% | 100% | 100% |

**What stands out**
- **The control loop's polling is the largest PC-side stage.** The loop reads the latest pose on its own 30 Hz clock rather than when a pose arrives, so a pose waits 14.6 ms at the median. IK is next, at 6.6 ms.
- **Hand poses arrive unevenly over Wi-Fi.** 23–36% of poses were overwritten before the loop read them. About as many frames reused a pose the loop had already read.
- **DDS between the two processes is sub-millisecond** at the median (0.46 ms), with no lost messages.
- **The headset hop varies most from run to run** (one-way median 19.7 ms in run 1 vs about 10.5 ms in runs 2–3) and has the longest tail.

### Method

**Clock and code.** Every PC-side stamp is `CLOCK_MONOTONIC`, from Python `time.perf_counter_ns()` and C++ `clock_gettime`. All processes run on one WSL2 kernel, so the stamps compare directly across processes. Unitree's Python code runs unmodified: a launcher installs timing wrappers in memory. The simulator is patched on a separate branch in a separate git worktree ([latency/patches](latency/patches)).

**Tracing one movement.**
- Each hand pose gets a sequence number, published through a seqlock next to Vuer's shared memory.
- Each control frame's ID and a per-message publish counter are written into `LowCmd_.reserve[0..1]`, and the simulator reads them back.
- "End to end" runs from Vuer receiving a pose, through the first frame that read it and the first bridge iteration that wrote `ctrl` from that frame's command, to the start of the next physics step.

**Statistics.** Each stage gets its median, p95 (numpy linear interpolation), max and n, pooled over the runs. The first 1 s after tracking starts is excluded as warm-up. The first IK solve after start took 39–48 ms and is reported separately.

**Headset → PC (estimates).**
- *Clock offset.* A page on the Quest ran 200 NTP-style timestamp exchanges with the PC before and after each run. Causality alone bounds the headset-to-PC clock offset: a message cannot arrive before it was sent, widened by 1 ms for `Date.now()` resolution. That bound was ±2.9–4.7 ms per sync. The headset clock drifted 7.9–22.8 ms between the two syncs, and the offset was interpolated linearly. One way = PC receive time − (headset send timestamp − offset).
  - **Check:** the floor of the one-way estimate in 10 s windows varied by at most 2.4 ms within a run, with no trend. No estimate was negative.
- *Round trip ÷ 2.* The PC sent a WebSocket ping every 250 ms on the Quest's own connection; the browser answers automatically. This assumes equal delay both ways, and it includes PC-side queueing behind the video frames going to the headset.

**Instrumentation overhead**, measured by timing each hook around a no-op: 2.1 µs per control frame, 1.7 µs per hand message, and 9.8 µs per DDS publish (most of it after the publish timestamp).

### Hardware and software

| | |
|---|---|
| PC | Intel Core Ultra 9 185H, Intel Arc integrated GPU, 31.4 GB RAM; Windows 11 Education 10.0.26200; power plan Balanced |
| WSL2 | WSL 2.6.3.0, kernel 6.6.87.2, Ubuntu 24.04.4; mirrored networking; 12 CPUs / 24 GB assigned |
| Network | PC and Quest 2 on the same home Wi-Fi: a Google Nest Wifi mesh system (Nest Wifi point with Google Assistant), connected by LAN cable to the main router. PC link: Intel Wi-Fi 6E AX211, 5 GHz, channel 149, 802.11ac, 866.7 Mbps, signal 93%. The Quest's own link rate was not recorded |
| Headset | Meta Quest 2, system software version 2.7 (as read from the headset by the operator), display at 120 Hz, hand-tracking frequency set to Auto; hand-tracking input in the Meta Quest Browser (browser version not recorded) |
| Software | Python 3.10.20; vuer 0.1.6 (aiohttp 3.13.5); CycloneDDS 0.10.2 (Python) and unitree_sdk2 (C++); CasADi 3.7.0; pinocchio 3.5.0; MuJoCo 3.3.6 |
| Code | xr_teleoperate `6bef474` and unitree_mujoco `1a37b05`, both with local uncommitted edits (diff hashes recorded per run); unitree_sdk2 `6d03531`; unitree_sdk2_python `d9467c5` |
| Configuration | G1_29 arm IK, no end effector, hand-tracking input, immersive display with the simulated head camera (640×360 JPEG over ZMQ), DDS domain 0, teleop without `--sim` (velocity limit active) |

The hardware, software, configuration and code state were identical in all three runs.

### Limitations

- **Not measured: the headset's own tracking latency** (camera → pose available in WebXR). Also not measured: how old a pose is when the browser sends it. Vuer sends the latest pose on a 30 Hz timer, and its timestamp is the send time. The "headset send" rows therefore start when the pose is sent, not when the hand moves.
- **The two headset rows are estimates under different assumptions.** They agree within 0.6 ms in runs 2–3 but differ by 9 ms in run 1.
- **"Joint command in physics" is the first physics step that uses the new setpoint.** It is not the time for the simulated arm to reach the target. The PD controller and the teleop's velocity limit add tracking lag on top (13–74% of publishes were velocity-limited), and that lag is not measured here.
- **The Vuer receive time is taken in Vuer's own event loop.** It includes any time that loop was busy: the loop also JPEG-encodes outgoing video (1.13 ms median per frame), and it stalled for up to 115 ms at least once.
- **Head pose was fixed.** The Quest sent no head pose (`CAMERA_MOVE`) during the runs, so teleop used its fixed default head position.
- **The operator could not see the robot during the runs.** The operator reported a blank view in VR: no camera feed and no virtual hands, even though video frames were being sent and hand data arrived at 30 Hz. The arms were moved without visual feedback. The PC-side load was the same as in normal use.
- **Scope.** Simulation only, so the real robot and its network are not covered. One PC, one Wi-Fi network, one operator, three runs. The local edits in the Unitree code are part of what was measured.

---

## Project structure

```
Xr_quest2_Unitree/
├── setup/
│   ├── 1_setup_wsl2.ps1          # WSL2 + networking (PowerShell, Admin)
│   ├── 2_install_deps.sh         # apt packages + Miniconda
│   ├── 3_clone_repos.sh          # clone all 4 repos
│   ├── 4_build_cpp.sh            # build unitree_sdk2 + unitree_mujoco
│   ├── 5_setup_python_env.sh     # conda env + Python packages
│   └── 6_generate_ssl.sh         # SSL certs for Quest 2 HTTPS
├── scripts/
│   ├── launch_sim.sh             # launch MuJoCo simulator
│   └── launch_teleop.sh          # launch teleoperation node
└── docs/
    └── architecture.md           # detailed system architecture
```

---

## Troubleshooting

**WSL window closes immediately** — Open Windows Terminal → Ubuntu tab to complete initial username/password setup.

**`conda: command not found`** — Run `source ~/miniconda3/etc/profile.d/conda.sh` first.

**CMake can't find MuJoCo headers** — Ensure the symlink exists:
```bash
ln -sfn ~/.mujoco/mujoco-3.3.6 ~/unitree_teleop/unitree_mujoco/simulate/mujoco
```

**Quest 2 browser shows security warning** — CA cert not installed on Quest 2. Repeat Step 7.

**Robot doesn't move after pressing `r`** — Check DDS domain ID matches between simulator and teleop node (both default to 0 for simulation).

---

## References

- [xr_teleoperate](https://github.com/unitreerobotics/xr_teleoperate)
- [unitree_mujoco](https://github.com/unitreerobotics/unitree_mujoco)
- [unitree_sdk2](https://github.com/unitreerobotics/unitree_sdk2)
- [televuer](https://github.com/unitreerobotics/televuer)
- [MuJoCo](https://github.com/google-deepmind/mujoco)
- [pinocchio](https://github.com/stack-of-tasks/pinocchio)
