"""
Test the adapter against the independent IEC104-RTU-Simulator (not built on c104).

1. Start the third-party simulator first (see README), listening on 127.0.0.1:2405, CA 5,
   using config/thirdparty/iec104rs.csv and config/thirdparty/iodata-test.csv (as data/test.csv).
2. Run:  python tests/thirdparty_test.py
"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = "http://127.0.0.1:8081"
results = []


def http(method, path, body=None):
    req = urllib.request.Request(API + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def time_ok(ev, max_s=5):
    """deviceTime must be close to receivedTime (catches time zone mistakes)."""
    from datetime import datetime
    if not ev.get("deviceTime"):
        return False
    d = datetime.fromisoformat(ev["deviceTime"].replace("Z", "+00:00"))
    r = datetime.fromisoformat(ev["receivedTime"].replace("Z", "+00:00"))
    return abs((r - d).total_seconds()) <= max_s


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {label} {detail}")


def point(ioa):
    code, v = http("GET", f"/api/points/rtu-sim/5/{ioa}")
    return v if code == 200 else None


log = open(ROOT / "tests/thirdparty-adapter.log", "w")
adapter = subprocess.Popen([sys.executable, "-u", "-m", "adapter", "--config", "config/thirdparty/adapter.yaml"],
                           cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
try:
    time.sleep(8)
    code, h = http("GET", "/health")
    check("connected to third-party simulator", h["devices"].get("rtu-sim", {}).get("connected"), json.dumps(h["devices"]))

    # This simulator answers the GI WITHOUT time stamps (common for real devices),
    # so in the snapshot all points arrive as the untimed type.
    expected = {  # ioa: (type, value)
        2001: ("M_DP_NA_1", "ON"), 2002: ("M_DP_NA_1", "OFF"),
        3001: ("M_SP_NA_1", False), 3002: ("M_SP_NA_1", True),
        1001: ("M_ME_NC_1", 230.5), 1002: ("M_ME_NC_1", 49.98),
        1003: ("M_ME_NB_1", 45.0), 1004: ("M_ME_NB_1", -12),
        1005: ("M_ME_NA_1", 0.5), 1006: ("M_ME_NA_1", -0.25),
    }
    for ioa, (typ, val) in expected.items():
        p = point(ioa)
        ok = p and p["type"] == typ and p["reason"] == "interrogation" and p["quality"] == "good" and (
            abs(p["value"] - val) < 0.001 if isinstance(val, float) else p["value"] == val)
        check(f"GI value IOA {ioa} {typ} = {val!r}", ok, f"(got {p['type']} {p['value']!r}, {p['reason']})" if p else "(missing)")

    p = point(1001)
    check("untimed value has deviceTime null", p and p["deviceTime"] is None)

    # breaker: select-before-operate, then the simulator sends the new status spontaneously
    code, r = http("POST", "/api/commands", {"device": "rtu-sim", "ca": 5, "ioa": 7001, "value": "OFF"})
    check("breaker OFF (select+execute) confirmed", r["status"] == "confirmed", f"({r.get('durationMs')} ms) {r.get('error') or ''}")
    time.sleep(2)
    p = point(2001)
    check("breaker status changed to OFF (live update, time-tagged type)",
          p and p["value"] == "OFF" and p["type"] == "M_DP_TB_1" and p["reason"] == "spontaneous", p and f"({p['value']}, {p['type']}, {p['reason']})")
    check("live update deviceTime converted to UTC correctly", p and time_ok(p), p and f"({p['deviceTime']} vs received {p['receivedTime']})")

    code, r = http("POST", "/api/commands", {"device": "rtu-sim", "ca": 5, "ioa": 7001, "value": "ON"})
    time.sleep(2)
    p = point(2001)
    check("breaker ON confirmed and status back to ON", r["status"] == "confirmed" and p and p["value"] == "ON", p and f"({p['value']})")

    code, r = http("POST", "/api/commands", {"device": "rtu-sim", "ca": 5, "ioa": 7002, "value": True})
    check("pump single command ON confirmed", r["status"] == "confirmed", f"({r.get('durationMs')} ms) {r.get('error') or ''}")
    time.sleep(2)
    p = point(3001)
    check("pump status changed to ON", p and p["value"] is True, p and f"({p['value']}, {p['type']}, {p['reason']})")

    ok, _ = http("POST", "/api/devices/rtu-sim/interrogation", {})
    check("REST General Interrogation accepted", ok == 200)
finally:
    adapter.terminate()
    adapter.wait(10)

print(f"\n{sum(results)}/{len(results)} checks passed (adapter log: tests/thirdparty-adapter.log)")
sys.exit(0 if all(results) else 1)
