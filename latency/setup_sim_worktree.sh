#!/bin/bash
# Build the latency-instrumented MuJoCo simulator in a separate git worktree.
#
# Creates ~/unitree_teleop/unitree_mujoco_latency on branch latency-measurement
# (from the HEAD of your unitree_mujoco clone), applies
# latency/patches/unitree_mujoco_latency.patch there and builds it into that
# worktree's own build/ folder. Your unitree_mujoco checkout and its binary are
# not modified.
#
# Run inside WSL:  bash latency/setup_sim_worktree.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
set +u; source "$HERE/../scripts/env.sh"; set -u

SRC="$TELEOP_WORKSPACE/unitree_mujoco"
WT="${LATENCY_SIM_WORKTREE:-$TELEOP_WORKSPACE/unitree_mujoco_latency}"
PATCH="$HERE/patches/unitree_mujoco_latency.patch"
MUJOCO_DIR="$HOME/.mujoco/mujoco-3.3.6"

if [ ! -d "$WT" ]; then
    git -C "$SRC" worktree add -b latency-measurement "$WT" HEAD
fi

cd "$WT"
if git apply --check "$PATCH" 2>/dev/null; then
    git apply "$PATCH"
    echo "patch applied"
elif git apply --reverse --check "$PATCH" 2>/dev/null; then
    echo "patch already applied"
else
    echo "ERROR: $PATCH does not apply to $WT" >&2
    exit 1
fi

cd "$WT/simulate"
ln -sfn "$MUJOCO_DIR" mujoco
mkdir -p build
cd build
cmake .. -DCMAKE_BUILD_TYPE=Release \
    -Dunitree_sdk2_DIR="$TELEOP_WORKSPACE/unitree_sdk2/install/lib/cmake/unitree_sdk2" > cmake.log
make unitree_mujoco -j"$(nproc)"
echo "built: $WT/simulate/build/unitree_mujoco"
