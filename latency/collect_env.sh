#!/bin/bash
# Record the hardware/software a latency run used. Called by run_teleop.sh.
#   bash latency/collect_env.sh <out_dir>
# Writes env_wsl.txt, env_windows.txt and git_state.txt. Wi-Fi SSID/BSSID and
# MAC addresses are not recorded.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${1:?usage: collect_env.sh <out_dir>}"
mkdir -p "$OUT"
source "$HERE/../scripts/env.sh"

{
    echo "date: $(date -Is)"
    echo "## kernel / distro"
    uname -srm
    grep -E '^(NAME|VERSION)=' /etc/os-release
    echo "## CPU (as seen by WSL)"
    lscpu | grep -E 'Model name|^CPU\(s\)|Thread\(s\) per core|Core\(s\) per socket'
    echo "## memory"
    free -h | head -2
    echo "## GPU"
    nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader 2>/dev/null || echo "nvidia-smi not available"
    echo "## teleop env"
    echo "IFACE=$IFACE PC_IP=$PC_IP UNITREE_SDK_DOMAIN_ID=$UNITREE_SDK_DOMAIN_ID MUJOCO_GL=$MUJOCO_GL"
    echo "CYCLONEDDS_URI=${CYCLONEDDS_URI:-<unset>}"
    ip -brief addr | awk '{print $1, $2, $3}'
    echo "## python packages"
    source ~/miniconda3/etc/profile.d/conda.sh && conda activate "$TELEOP_CONDA_ENV"
    python - <<'EOF'
import sys, importlib.metadata as md
print("python", sys.version.split()[0])
for p in ["vuer", "aiohttp", "msgpack", "cyclonedds", "casadi", "numpy", "mujoco", "opencv-python", "pyzmq"]:
    try:
        print(p, md.version(p))
    except Exception:
        print(p, "n/a")
try:
    import pinocchio
    print("pinocchio", pinocchio.__version__)
except Exception as e:
    print("pinocchio n/a", e)
EOF
    echo "## MuJoCo C library"
    ls -d "$HOME"/.mujoco/mujoco-* 2>/dev/null
} > "$OUT/env_wsl.txt" 2>&1

PS1_WIN="$(wslpath -w "$HERE/collect_env_windows.ps1")"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$PS1_WIN" > "$OUT/env_windows.txt" 2>&1

{
    for r in "$HERE/.." \
             "$TELEOP_WORKSPACE/xr_teleoperate" \
             "$TELEOP_WORKSPACE/xr_teleoperate/teleop/televuer" \
             "$TELEOP_WORKSPACE/xr_teleoperate/teleop/teleimager" \
             "$TELEOP_WORKSPACE/unitree_mujoco" \
             "$TELEOP_WORKSPACE/unitree_mujoco_latency" \
             "$TELEOP_WORKSPACE/unitree_sdk2" \
             "$TELEOP_WORKSPACE/unitree_sdk2_python"; do
        [ -d "$r" ] || continue
        if [[ "$(cd "$r" && pwd)" == /mnt/* ]] && command -v git.exe > /dev/null; then
            # Repo on the Windows drive: ask Windows git, WSL git misreads line endings there.
            WIN_R="$(wslpath -w "$r")"
            g() { git.exe -C "$WIN_R" "$@"; }
        else
            g() { git -c safe.directory='*' -C "$r" "$@"; }
        fi
        echo "## $(cd "$r" && pwd)"
        echo "branch: $(g rev-parse --abbrev-ref HEAD 2>/dev/null)  commit: $(g rev-parse HEAD 2>/dev/null)"
        echo "uncommitted diff sha256: $(g diff 2>/dev/null | sha256sum | cut -c1-16)"
        g status --porcelain --untracked-files=no 2>/dev/null
    done
} > "$OUT/git_state.txt" 2>&1
echo "environment recorded in $OUT"
