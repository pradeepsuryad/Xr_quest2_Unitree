#!/bin/bash
# Terminal 1 of a latency run: the instrumented simulator, set up like t1.sh.
#
#   bash latency/run_sim.sh <run_name>
#
# Logs go to ~/latency_runs/<run_name>/ (override the root with LATENCY_RUNS).
# The simulator reads config.yaml from next to its binary, so the worktree gets a
# copy of your config.yaml, and your scene (with your local model edits) is
# passed by absolute path with -s.
set -eo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../scripts/env.sh"

RUN="${1:?usage: run_sim.sh <run_name>}"
RUN_DIR="${LATENCY_RUNS:-$HOME/latency_runs}/$RUN"
WT="${LATENCY_SIM_WORKTREE:-$TELEOP_WORKSPACE/unitree_mujoco_latency}"
BIN="$WT/simulate/build/unitree_mujoco"
CFG="$TELEOP_WORKSPACE/unitree_mujoco/simulate/config.yaml"

[ -x "$BIN" ] || { echo "No instrumented simulator at $BIN. Run: bash latency/setup_sim_worktree.sh"; exit 1; }
[ -e "$RUN_DIR/sim_step.csv" ] && { echo "$RUN_DIR already has simulator logs. Use a new run name."; exit 1; }
mkdir -p "$RUN_DIR"

# Same config edits t1.sh makes, on your config.yaml.
sed -i "s/^robot: .*/robot: \"g1\"/" "$CFG"
sed -i "s/^interface: .*/interface: \"$IFACE\"/" "$CFG"
cp "$CFG" "$WT/simulate/config.yaml"
SCENE_FILE=$(sed -nE 's/^robot_scene:[[:space:]]*"?([^"#[:space:]]+)"?.*/\1/p' "$CFG")
SCENE="$TELEOP_WORKSPACE/unitree_mujoco/unitree_robots/g1/${SCENE_FILE:-scene.xml}"
[ -f "$SCENE" ] || { echo "Scene not found: $SCENE"; exit 1; }

export LATENCY_LOG_DIR="$RUN_DIR"
echo "=== Latency T1: instrumented sim  run=$RUN  iface=$IFACE  domain=$UNITREE_SDK_DOMAIN_ID  MUJOCO_GL=$MUJOCO_GL"
echo "    scene=$SCENE"
echo "    logs=$RUN_DIR"
cd "$WT/simulate"
exec "$BIN" -s "$SCENE"
