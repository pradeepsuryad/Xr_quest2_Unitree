#!/bin/bash
# Terminal 2 of a latency run: Unitree's teleop (unchanged, with latency hooks)
# plus the clock-sync page. Same teleop arguments as t2.sh.
#
#   bash latency/run_teleop.sh <run_name> [--input hand|controller] [extra teleop args]
#
# Start run_sim.sh and t3.sh first.
set -eo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../scripts/env.sh"
source ~/miniconda3/etc/profile.d/conda.sh
conda activate "$TELEOP_CONDA_ENV"

RUN="${1:?usage: run_teleop.sh <run_name> [--input hand|controller] [extra teleop args]}"
shift
INPUT="hand"
EXTRA=()
while [ $# -gt 0 ]; do
    case "$1" in
        --input) INPUT="$2"; shift 2 ;;
        *) EXTRA+=("$1"); shift ;;
    esac
done
RUN_DIR="${LATENCY_RUNS:-$HOME/latency_runs}/$RUN"
SYNC_PORT="${LATENCY_SYNC_PORT:-8013}"

[ -e "$RUN_DIR/frames.csv" ] && { echo "$RUN_DIR already has teleop logs. Use a new run name."; exit 1; }
mkdir -p "$RUN_DIR"

bash "$HERE/collect_env.sh" "$RUN_DIR/env" > "$RUN_DIR/collect_env.log" 2>&1 \
    || echo "warning: collect_env.sh failed (see $RUN_DIR/collect_env.log)"

python "$HERE/sync_server.py" --run-dir "$RUN_DIR" --port "$SYNC_PORT" > "$RUN_DIR/sync_server.log" 2>&1 &
SYNC_PID=$!
trap 'kill $SYNC_PID 2>/dev/null || true' EXIT

echo ""
echo "=========================================================="
echo "  Latency run: $RUN   (input: $INPUT)"
echo "  1. Quest browser: https://$PC_IP:$SYNC_PORT  -> Sync BEFORE run"
echo "  2. Quest browser: https://$PC_IP:8012/?ws=wss://$PC_IP:8012  -> enter VR"
echo "     (the ?ws= part is required; without it the page never connects)"
echo "  3. Here: press r, move both arms for ~2 minutes"
echo "  4. Exit VR, back to https://$PC_IP:$SYNC_PORT -> Sync AFTER run"
echo "  5. Here: press q"
echo "  Logs: $RUN_DIR"
echo "=========================================================="
echo ""

cd "$TELEOP_DIR"
LATENCY_RUN_DIR="$RUN_DIR" python "$HERE/teleop_instrumented.py" \
    --arm G1_29 --display-mode immersive --input-mode "$INPUT" \
    --network-interface "$IFACE" --img-server-ip 127.0.0.1 "${EXTRA[@]}"
