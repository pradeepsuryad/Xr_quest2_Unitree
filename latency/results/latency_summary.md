Runs: run1, run2, run3. Times in ms. Pooled over all runs. First 1 s after pressing r excluded as warm-up.

| Stage | Median | p95 | Max | n |
|---|---:|---:|---:|---:|
| Headset -> PC, one way (clock-offset method) **(estimate)** | 13.2 | 70.6 | 371 | 13246 |
| Headset <-> PC round trip / 2 (WebSocket ping) **(estimate)** | 15.3 | 62.2 | 194 | 1805 |
| Vuer: message received -> pose in shared memory | 0.259 | 0.460 | 120 | 13246 |
| Pose waits for the 30 Hz control loop | 14.6 | 31.4 | 45.9 | 9237 |
| Pose read + frame conversion (get_tele_data) | 0.375 | 0.641 | 11.1 | 13214 |
| IK solve (solve_ik) | 6.61 | 14.6 | 85.8 | 13214 |
| Hand-off -> first DDS publish (250 Hz thread) | 2.58 | 5.54 | 78.1 | 13211 |
| DDS publish -> receive in simulator | 0.463 | 2.57 | 23.1 | 86219 |
| Sim receive -> ctrl written (1 kHz bridge) | 0.514 | 1.07 | 14.6 | 83573 |
| ctrl written -> next physics step starts | 1.03 | 2.50 | 26.3 | 83573 |
| Physics step (mj_step) | 0.232 | 0.422 | 17.6 | 225822 |
| End to end on PC: pose received -> command in physics | 28.3 | 46.1 | 100 | 9234 |
| Headset send -> command in physics **(estimate)** | 41.3 | 64.4 | 145 | 9232 |

Detail:

| Measurement | Median | p95 | Max | n |
|---|---:|---:|---:|---:|
| Vuer: receive loop -> handler starts | 0.112 | 0.212 | 120 | 13246 |
| Vuer: HAND_MOVE handler (writes shared memory) | 0.146 | 0.262 | 11.9 | 13246 |
| Control loop: pose read end -> IK start | 0.068 | 0.141 | 12.1 | 13214 |
| Control loop: IK end -> ctrl_dual_arm | 0.024 | 0.039 | 5.63 | 13214 |
| Python DDS Write() call | 0.380 | 0.633 | 23.0 | 86219 |
| Control loop: head image fetch (ZMQ) | 0.026 | 0.042 | 1.18 | 13214 |
| Control loop: render_to_xr | 0.038 | 0.070 | 1.69 | 13214 |
| Control loop period | 33.6 | 37.4 | 87.9 | 13211 |
| Vuer: JPEG-encode one video frame (same event loop as poses) | 1.13 | 2.04 | 13.8 | 12943 |
| Vuer: pack + queue one video message | 0.035 | 0.056 | 4.43 | 11758 |
| Vuer event-loop lag (10 ms probe) | 0.037 | 0.475 | 115 | 44576 |
| WebSocket ping round trip (full) | 30.5 | 124 | 387 | 1805 |

Per-run medians (ms):

| Run | e2e | ik | dds | step | shm_wait | h_oneway | h_rtt_half |
|---|---:|---:|---:|---:|---:|---:|---:|
| run1 | 28.0 | 6.18 | 0.459 | 0.222 | 14.7 | 19.7 | 28.7 |
| run2 | 28.6 | 6.97 | 0.468 | 0.238 | 14.7 | 10.4 | 11.0 |
| run3 | 28.4 | 6.77 | 0.463 | 0.238 | 14.5 | 10.7 | 10.7 |

Rates (Hz):

| Stream | run1 | run2 | run3 |
|---|---:|---:|---:|
| pose messages received | 29.3 | 29.7 | 29.0 |
| CAMERA_MOVE received | 0.0 | 0.0 | 0.0 |
| control loop | 29.3 | 29.3 | 29.2 |
| rt/lowcmd publishes | 193.9 | 189.8 | 188.7 |
| physics steps | 500.0 | 500.0 | 500.0 |
| video frames sent to headset | 26.9 | 26.4 | 24.6 |

Counts and checks:

| Item | run1 | run2 | run3 |
|---|---:|---:|---:|
| analysis window (s) | 160.27 | 148.06 | 143.31 |
| warm-up frames excluded | 29 | 30 | 29 |
| first IK solve after start (ms) | 48.38 | 39.45 | 45.73 |
| control-loop frames | 4696 | 4331 | 4187 |
| pose messages in window | 4703 | 4390 | 4150 |
| poses used by a frame | 2892 | 3272 | 3073 |
| frames that re-read an old pose | 1716 | 989 | 1033 |
| poses never read | 1712 | 1024 | 977 |
| frames that read during a pose write | 88 | 70 | 81 |
| publishes not received by sim | 0 | 0 | 0 |
| IK success (%) | 100.00 | 100.00 | 100.00 |
| IK iterations (median) | 5.00 | 7.00 | 6.00 |
| publishes velocity-clipped (%) | 13.12 | 74.45 | 41.05 |
| sim timestep (ms) | 2.00 | 2.00 | 2.00 |
| sim real-time factor | 1.00 | 1.00 | 1.00 |
| clock offset +/- (ms) | 4.70 | 3.08 | 3.16 |
| clock drift over run (ms) | 22.75 | 9.97 | 7.85 |
- run1 sync 'before': 200 exchanges, best RTT 5.96 ms, offset known to +/- 2.86 ms
- run1 sync 'after': 200 exchanges, best RTT 10.96 ms, offset known to +/- 4.70 ms
- run2 sync 'before': 200 exchanges, best RTT 6.95 ms, offset known to +/- 2.96 ms
- run2 sync 'after': 200 exchanges, best RTT 6.96 ms, offset known to +/- 3.08 ms
- run3 sync 'before': 200 exchanges, best RTT 6.94 ms, offset known to +/- 2.94 ms
- run3 sync 'after': 200 exchanges, best RTT 5.94 ms, offset known to +/- 3.16 ms
