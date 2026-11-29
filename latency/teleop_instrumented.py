#!/usr/bin/env python3
"""Run Unitree's teleop_hand_and_arm.py unchanged, with latency hooks installed.

Run it from xr_teleoperate/teleop (the same working directory t2.sh uses) with
the same arguments you would pass to teleop_hand_and_arm.py:

    LATENCY_RUN_DIR=~/latency_runs/run1 \
        python /path/to/latency/teleop_instrumented.py --arm G1_29 --input-mode hand ...

See lat_hooks.py for what is timed. The teleop script itself is not modified.
"""
import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.append(HERE)
import lat_hooks  # noqa: E402


def main():
    script = os.path.abspath(os.environ.get("TELEOP_SCRIPT", "teleop_hand_and_arm.py"))
    if not os.path.isfile(script):
        sys.exit(f"[latency] {script} not found; run from xr_teleoperate/teleop")
    lat_hooks.install()
    lat_hooks.write_meta(os.path.join(lat_hooks.RUN_DIR, "meta_teleop.json"),
                         {"teleop_script": script, "teleop_args": sys.argv[1:], "cwd": os.getcwd()})
    # Make the interpreter state match `python teleop_hand_and_arm.py ...`.
    sys.argv = [script] + sys.argv[1:]
    sys.path[0] = os.path.dirname(script)
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
