"""
End-to-end test: starts the simulator and the adapter, then checks values, JSON,
commands (confirmed / refused / invalid) and reconnect, through the REST API only.
Uses its own ports, so it can run next to your normal setup.

Run:  python tests/e2e_test.py
"""
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
IEC_PORT, API_PORT = 12404, 18080
TEST_CONFIG = ROOT / "tests/e2e_config.yaml"
procs, results = {}, []


def start(name, args):
    log = open(ROOT / f"tests/{name}.log", "w")
    procs[name] = subprocess.Popen([PY, "-u", *args], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)


def stop(name):
    p = procs.pop(name, None)
    if p:
        p.terminate()
        p.wait(10)


def http(method, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{API_PORT}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def point(ioa):
    code, v = http("GET", f"/points/substation-A/1/{ioa}")
    return v if code == 200 else {}


def command(ioa, value):
    return http("POST", "/commands", {"device": "substation-A", "ca": 1, "ioa": ioa, "value": value})


def time_ok(ev, max_s=5):
    """deviceTime must be close to receivedTime (catches time zone mistakes)."""
    if not ev.get("deviceTime"):
        return False
    d = datetime.fromisoformat(ev["deviceTime"].replace("Z", "+00:00"))
    r = datetime.fromisoformat(ev["receivedTime"].replace("Z", "+00:00"))
    return abs((r - d).total_seconds()) <= max_s


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {label} {detail}")


try:
    cfg = yaml.safe_load((ROOT / "config/adapter.yaml").read_text(encoding="utf-8"))
    cfg["signals_file"] = str(ROOT / "config/signals.csv")
    cfg["devices"][0]["port"] = IEC_PORT
    cfg["api"]["port"] = API_PORT
    TEST_CONFIG.write_text(yaml.safe_dump(cfg), encoding="utf-8")

    start("simulator", ["simulator/simulator.py", "--port", str(IEC_PORT), "--api-port", "0"])
    time.sleep(1)
    start("adapter", ["-m", "adapter", "--config", str(TEST_CONFIG)])
    time.sleep(14)

    # 1. IEC 104 -> JSON
    code, h = http("GET", "/health")
    check("adapter connected to device", code == 200 and h["devices"]["substation-A"]["connected"])
    v = point(1001)
    print("      example:", json.dumps(v))
    check("voltage as JSON with name/unit", v.get("name") == "Line 1 voltage" and v.get("unit") == "kV")
    check("device time converted to UTC correctly", time_ok(v), f"({v.get('deviceTime')} vs {v.get('receivedTime')})")
    check("value updates live (spontaneous)", v.get("reason") == "spontaneous")
    check("breaker from GI snapshot", point(2001).get("reason") == "interrogation" and point(2001).get("value") == "ON")
    t = point(1003).get("value")
    check("scaled temperature uses scale 0.1", t is not None and 40 <= t <= 50, f"(value={t})")
    check("energy counter received", point(4001).get("type") == "M_IT_NA_1")
    code, pts = http("GET", "/points?device=substation-A")
    check("GET /points", code == 200 and len(pts) >= 7, f"({len(pts)} points)")

    # 2. JSON -> IEC 104
    code, r = command(5001, "OPEN")
    check("breaker OPEN (select + execute) confirmed", code == 200 and r["status"] == "confirmed", f"({r.get('durationMs')} ms)")
    time.sleep(1)
    b = point(2001)
    check("breaker status changed to OFF", b.get("value") == "OFF" and b.get("reason") == "command_result_remote")
    code, r = command(5002, 42.5)
    check("set-point confirmed", code == 200 and r["status"] == "confirmed")
    time.sleep(1)
    check("power limit updated to 42.5", point(1004).get("value") == 42.5)
    code, r = command(1001, 1)
    check("command on non-command point rejected", code == 400 and r["status"] == "rejected", r.get("error", ""))
    code, r = command(5001, "BANANA")
    check("invalid command value rejected", code == 400, r.get("error", ""))

    # 3. traffic trace
    code, ev = http("GET", "/events")
    texts = [e["text"] for e in ev]
    check("trace shows IEC 104 select/execute", any("SELECT OPEN" in t for t in texts) and any("EXECUTE OPEN" in t for t in texts))

    # 4. device refuses commands + reconnect after device restart
    stop("simulator")
    time.sleep(1)
    start("simulator", ["simulator/simulator.py", "--port", str(IEC_PORT), "--api-port", "0", "--refuse-commands"])
    time.sleep(8)
    code, r = command(5001, "CLOSE")
    check("refused breaker command reported as failed", r["status"] == "failed" and "refused" in r["error"], r.get("error", ""))
    code, r = command(5002, 99)
    check("refused set-point reported as failed", r["status"] == "failed" and "refused" in r["error"], r.get("error", ""))
    code, h = http("GET", "/health")
    check("reconnected after device restart", h["devices"]["substation-A"]["connected"])
    check("GI sent again after reconnect", point(1001).get("value") is not None and point(2001).get("reason") == "interrogation")
finally:
    for name in ["adapter", "simulator"]:
        stop(name)
    TEST_CONFIG.unlink(missing_ok=True)

print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)
