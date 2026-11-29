#!/bin/bash
# Single source of truth for the teleop stack environment.
# Sourced by t1.sh, t2.sh, t3.sh, t4.sh, launch_sim.sh, launch_teleop.sh.
# Override any value at the call site, e.g.:
#   UNITREE_SDK_DOMAIN_ID=1 bash t1.sh   # run sim on domain 1

# DDS: domain 0 = real robot path, domain 1 = sim path.
# Sim and teleop process MUST agree, or arms won't follow.
export UNITREE_SDK_DOMAIN_ID="${UNITREE_SDK_DOMAIN_ID:-0}"

# Active network interface (auto-detect, override with IFACE=eth0 ...).
if [ -z "$IFACE" ]; then
    IFACE=$(ip route get 1.1.1.1 2>/dev/null | grep -oP 'dev \K\S+')
    IFACE="${IFACE:-eth0}"
fi
export IFACE

# Windows-side IP visible to Quest (mDNS / mirrored mode works too).
if [ -z "$PC_IP" ]; then
    PC_IP=$(ip route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}' | head -1)
    if [ -z "$PC_IP" ]; then PC_IP=$(hostname -I | awk '{print $1}'); fi
fi
export PC_IP

# MuJoCo: prefer egl (GPU offscreen via NVIDIA WSL driver); fall back to glx for software.
export MUJOCO_GL="${MUJOCO_GL:-egl}"
export LD_LIBRARY_PATH="$HOME/.mujoco/mujoco-3.3.6/lib:$LD_LIBRARY_PATH"
export DISPLAY="${DISPLAY:-:0}"
export LIBGL_ALWAYS_SOFTWARE="${LIBGL_ALWAYS_SOFTWARE:-0}"

# Conda env name used by t2/t3/t4.
export TELEOP_CONDA_ENV="${TELEOP_CONDA_ENV:-unitree_xr}"

# Workspace paths.
export TELEOP_WORKSPACE="${TELEOP_WORKSPACE:-$HOME/unitree_teleop}"
export TELEOP_DIR="$TELEOP_WORKSPACE/xr_teleoperate/teleop"
