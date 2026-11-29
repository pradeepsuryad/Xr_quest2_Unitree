#!/usr/bin/env python3
"""Send start/stop to teleop_hand_and_arm.py running with --ipc (validation only).

Same effect as pressing r / q in its terminal. Usage: python ipc_cmd.py start|stop
"""
import sys
import uuid

import zmq

CMDS = {"start": "CMD_START", "stop": "CMD_STOP"}

if len(sys.argv) != 2 or sys.argv[1] not in CMDS:
    sys.exit("usage: ipc_cmd.py start|stop")
sock = zmq.Context.instance().socket(zmq.REQ)
sock.setsockopt(zmq.RCVTIMEO, 5000)
sock.setsockopt(zmq.LINGER, 0)
sock.connect("ipc://@xr_teleoperate_data.ipc")
sock.send_json({"reqid": uuid.uuid4().hex, "cmd": CMDS[sys.argv[1]]})
print(sock.recv_json())
