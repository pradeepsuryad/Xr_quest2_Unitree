#!/bin/bash
# Check the whole instrumentation without the headset.
#
#   bash latency/validate.sh [run_name] [stream_seconds] [hand|controller]
#
# Starts the instrumented sim, the sim image server (same args as t3.sh), the
# instrumented teleop in --ipc mode and fake_headset.py (which stands in for the
# Quest and also runs the clock sync), presses r / q over IPC, then analyzes.
# Numbers from this run only show the tooling works. They are not headset numbers.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
set +u
source "$HERE/../scripts/env.sh"
source ~/miniconda3/etc/profile.d/conda.sh
conda activate "$TELEOP_CONDA_ENV"
set -u

RUN="${1:-validate_$(date +%Y%m%d_%H%M%S)}"
DUR="${2:-40}"
INPUT="${3:-hand}"
RUN_DIR="${LATENCY_RUNS:-$HOME/latency_runs}/$RUN"

for port in 8012 8013 55555; do
    if ss -ltn "sport = :$port" | grep -q LISTEN; then
        echo "Port $port is in use. Stop the running teleop / image server first."; exit 1
    fi
done
if pgrep -x unitree_mujoco > /dev/null; then
    echo "A simulator is already running. Stop it first."; exit 1
fi
mkdir -p "$RUN_DIR"

PIDS=()
cleanup() {
    for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null; done
    sleep 2
    for p in "${PIDS[@]}"; do kill -9 "$p" 2>/dev/null; done
}
trap cleanup EXIT

wait_for() {  # wait_for <seconds> <command...>
    local t=$1; shift
    for _ in $(seq "$t"); do "$@" && return 0; sleep 1; done
    return 1
}

echo "[validate] run dir: $RUN_DIR"
bash "$HERE/run_sim.sh" "$RUN" > "$RUN_DIR/sim.out" 2>&1 &
PIDS+=($!)
wait_for 40 test -s "$RUN_DIR/sim_meta.csv" || { echo "sim did not start; see $RUN_DIR/sim.out"; exit 1; }
echo "[validate] sim up"

( cd "$TELEOP_DIR" && exec python sim_image_server.py \
    --model "$TELEOP_WORKSPACE/unitree_mujoco/unitree_robots/g1/scene.xml" \
    --interface "$IFACE" --domain "$UNITREE_SDK_DOMAIN_ID" \
    --width 640 --height 360 --fps 30 --quality 80 \
    --pip-camera third_person --pip-scale 0.28 ) > "$RUN_DIR/image_server.out" 2>&1 &
PIDS+=($!)
sleep 6
echo "[validate] image server started"

bash "$HERE/run_teleop.sh" "$RUN" --input "$INPUT" --ipc > "$RUN_DIR/teleop.out" 2>&1 &
TELEOP=$!
PIDS+=($TELEOP)
wait_for 120 grep -q "Press \[r\]" "$RUN_DIR/teleop.out" || { echo "teleop not ready; see $RUN_DIR/teleop.out"; exit 1; }
echo "[validate] teleop ready"

python "$HERE/fake_headset.py" --input "$INPUT" --duration "$DUR" --sync-port "${LATENCY_SYNC_PORT:-8013}" \
    --run-dir "$RUN_DIR" > "$RUN_DIR/fake.out" 2>&1 &
FAKE=$!
PIDS+=($FAKE)
sleep 10   # clock sync (~4 s), then the fake headset connects and streams
python "$HERE/ipc_cmd.py" start
echo "[validate] started tracking; streaming for the rest of ${DUR}s, then post-run sync"
wait "$FAKE"
python "$HERE/ipc_cmd.py" stop
wait_for 60 bash -c "! kill -0 $TELEOP 2>/dev/null" || echo "[validate] teleop did not exit in 60 s"
echo "[validate] stopped; analyzing"
cleanup
trap - EXIT
python "$HERE/analyze.py" "$RUN_DIR" --out "$RUN_DIR/analysis"
