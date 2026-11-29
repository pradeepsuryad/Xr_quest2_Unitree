#!/usr/bin/env python3
"""Clock-offset sync between the Quest browser and the PC.

Serves a small HTTPS page (default port 8013) that runs NTP-style exchanges
over a WebSocket. The page stamps Date.now() (the same clock Vuer puts in each
HAND_MOVE `ts`); this server stamps CLOCK_MONOTONIC (time.perf_counter_ns, the
clock every PC-side latency log uses). Each exchange i gives four stamps:

    t1  headset, request sent       t2  PC, request received
    t3  PC, reply sent              t4  headset, reply received

analyze.py turns them into an interval for theta = headset_clock - pc_clock
using causality only (a message cannot arrive before it was sent):
    theta >= t1 - t2   and   theta <= t4 + 1 ms - t3   (1 ms = Date.now() resolution)

Rows go to <run_dir>/sync_NN_<label>.csv. Run once before and once after each
session ("before" / "after" buttons) so drift can be measured.
"""
import argparse
import asyncio
import glob
import json
import os
import ssl
import sys
import time
from pathlib import Path

from aiohttp import WSMsgType, web

perf_ns = time.perf_counter_ns
wall_ns = time.time_ns

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Latency clock sync</title>
<style>
 body{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:0;padding:24px;text-align:center}
 button{font-size:28px;padding:22px 30px;margin:12px;border-radius:12px;border:0;background:#2b6cb0;color:#fff;min-width:320px}
 button:disabled{background:#555}
 #status{font-size:24px;margin-top:20px;white-space:pre-line}
</style></head><body>
<h1>Clock sync</h1>
<p>Press the button that matches where you are in the run. Takes about 5 seconds.</p>
<button id="b1" onclick="run('before')">Sync BEFORE run</button><br>
<button id="b2" onclick="run('after')">Sync AFTER run</button>
<div id="status">Ready.</div>
<hr style="margin:28px 0;border-color:#444">
<button onclick="testRobot()" style="background:#555">Test robot connection</button><br>
<button onclick="openRobot()" style="background:#2f855a">Open robot view (VR)</button>
<div id="robot" style="font-size:22px;margin-top:12px;white-space:pre-line"></div>
<script>
const VUER = 'https://' + location.hostname + ':8012/?ws=wss://' + location.hostname + ':8012';
function openRobot(){ window.open(VUER, '_blank'); }
function testRobot(){
  const out = document.getElementById('robot');
  out.textContent = 'testing wss://' + location.hostname + ':8012 ...';
  let done = false;
  const ws = new WebSocket('wss://' + location.hostname + ':8012/');
  const timer = setTimeout(() => { if (!done){ done = true; out.textContent = 'FAILED: no answer in 5 s'; try{ws.close();}catch(e){} } }, 5000);
  ws.onopen = () => { if (!done){ done = true; clearTimeout(timer); out.textContent = 'OK: robot server reachable from this headset'; ws.close(); } };
  ws.onerror = () => { if (!done){ done = true; clearTimeout(timer);
    out.textContent = 'FAILED: secure WebSocket to port 8012 refused.\\nOpen https://' + location.hostname + ':8012 , accept the certificate warning, then test again.'; } };
}
const N = 200, GAP_MS = 15;
let busy = false;
function show(s){ document.getElementById('status').textContent = s; }
function sleep(ms){ return new Promise(r => setTimeout(r, ms)); }
function exchange(ws, i, prev){
  return new Promise((resolve, reject) => {
    let t1 = 0, p1 = 0;
    const timer = setTimeout(() => reject(new Error('no reply for exchange ' + i)), 3000);
    ws.onmessage = (ev) => {
      const t4 = Date.now(), p4 = performance.now();
      clearTimeout(timer);
      resolve({reply: JSON.parse(ev.data), t1, p1, t4, p4});
    };
    t1 = Date.now(); p1 = performance.now();
    ws.send(JSON.stringify({type:'ping', i, t1, p1, prev}));
  });
}
async function run(label){
  if (busy) return; busy = true;
  document.getElementById('b1').disabled = document.getElementById('b2').disabled = true;
  try {
    const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('cannot connect')); });
    ws.send(JSON.stringify({type:'hello', label, ua: navigator.userAgent, timeOrigin: performance.timeOrigin}));
    let prev = null, lo = -Infinity, hi = Infinity, best = Infinity;
    for (let i = 0; i < N; i++){
      const x = await exchange(ws, i, prev);
      const t2 = x.reply.t2 / 1e6, t3 = x.reply.t3 / 1e6;   // PC monotonic, ms
      lo = Math.max(lo, x.t1 - t2); hi = Math.min(hi, x.t4 + 1 - t3);
      best = Math.min(best, (x.t4 - x.t1) - (t3 - t2));
      prev = {i, t4: x.t4, p4: x.p4};
      if (i % 20 === 0) show(label + ': ' + i + ' / ' + N);
      await sleep(GAP_MS);
    }
    const saved = await new Promise((res) => { ws.onmessage = (ev) => res(JSON.parse(ev.data)); ws.send(JSON.stringify({type:'done', prev})); });
    ws.close();
    show('DONE (' + label + ')  saved ' + saved.rows + ' exchanges\\n' +
         'best round trip ' + best.toFixed(1) + ' ms\\n' +
         'offset known to within +/- ' + ((hi - lo) / 2).toFixed(2) + ' ms');
  } catch (e) {
    show('FAILED: ' + e.message);
  } finally {
    busy = false;
    document.getElementById('b1').disabled = document.getElementById('b2').disabled = false;
  }
}
</script></body></html>
"""

HEADER = "session,label,i,t1_ms,p1_ms,t2_ns,t3_ns,t4_ms,p4_ms,t2_wall_ns\n"


def resolve_cert(cert, key):
    """Same search order as televuer: args, env, ~/.config/xr_teleoperate, televuer repo root."""
    if cert and key:
        return cert, key
    env_c, env_k = os.getenv("XR_TELEOP_CERT"), os.getenv("XR_TELEOP_KEY")
    if env_c and env_k:
        return env_c, env_k
    conf = Path.home() / ".config" / "xr_teleoperate"
    if (conf / "cert.pem").exists() and (conf / "key.pem").exists():
        return str(conf / "cert.pem"), str(conf / "key.pem")
    root = Path.home() / "unitree_teleop" / "xr_teleoperate" / "teleop" / "televuer"
    return str(root / "cert.pem"), str(root / "key.pem")


def make_app(run_dir):
    async def index(request):
        return web.Response(text=PAGE, content_type="text/html")

    async def health(request):
        return web.json_response({"ok": True, "t_mono_ns": perf_ns()})

    async def ws_handler(request):
        ws = web.WebSocketResponse(max_msg_size=1 << 20)
        await ws.prepare(request)
        fh, session, label, rows = None, None, None, 0
        pending = {}

        def write_row(prev):
            nonlocal rows
            if not prev or fh is None:
                return
            i = prev.get("i")
            if i not in pending:
                return
            t1, p1, t2, t3, t2w = pending.pop(i)
            fh.write(f"{session},{label},{i},{t1},{p1},{t2},{t3},{prev.get('t4')},{prev.get('p4')},{t2w}\n")
            rows += 1

        async for msg in ws:
            t2 = perf_ns()
            t2w = wall_ns()
            if msg.type != WSMsgType.TEXT:
                continue
            m = json.loads(msg.data)
            kind = m.get("type")
            if kind == "ping":
                write_row(m.get("prev"))
                t3 = perf_ns()
                pending[m["i"]] = (m.get("t1"), m.get("p1"), t2, t3, t2w)
                await ws.send_str(json.dumps({"type": "pong", "i": m["i"], "t2": t2, "t3": t3}))
            elif kind == "hello":
                label = "".join(c for c in str(m.get("label", "x")) if c.isalnum())[:16] or "x"
                session = len(glob.glob(os.path.join(run_dir, "sync_*.csv"))) + 1
                path = os.path.join(run_dir, f"sync_{session:02d}_{label}.csv")
                fh = open(path, "w")
                fh.write(HEADER)
                with open(os.path.join(run_dir, f"sync_{session:02d}_{label}.json"), "w") as jf:
                    json.dump({"ua": m.get("ua"), "timeOrigin": m.get("timeOrigin"),
                               "t_hello_mono_ns": t2, "t_hello_wall_ns": t2w,
                               "peer": request.remote}, jf, indent=2)
                print(f"[sync] session {session} '{label}' from {request.remote}", flush=True)
            elif kind == "done":
                write_row(m.get("prev"))
                if fh is not None:
                    fh.close()
                    fh = None
                print(f"[sync] session {session} '{label}': {rows} exchanges saved", flush=True)
                await ws.send_str(json.dumps({"type": "saved", "rows": rows, "session": session}))
        if fh is not None:
            fh.close()
        return ws

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.router.add_get("/ws", ws_handler)
    return app


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--port", type=int, default=int(os.getenv("LATENCY_SYNC_PORT", "8013")))
    ap.add_argument("--cert")
    ap.add_argument("--key")
    args = ap.parse_args()
    os.makedirs(args.run_dir, exist_ok=True)
    cert, key = resolve_cert(args.cert, args.key)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(certfile=cert, keyfile=key)
    print(f"[sync] https://0.0.0.0:{args.port}/  cert={cert}  run_dir={args.run_dir}", flush=True)
    web.run_app(make_app(args.run_dir), host="0.0.0.0", port=args.port, ssl_context=ctx, print=None)


if __name__ == "__main__":
    sys.exit(main())
