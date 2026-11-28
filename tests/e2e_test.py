"""
End-to-end smoke test: broker + simulator + adapter, then checks MQTT, REST,
commands and reconnect. Run:  python tests/e2e_test.py
"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import paho.mqtt.client as mqtt

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
# Own ports, so the test can run while you have the normal stack (1883 / 2404 / 8080) running
MQTT_PORT, IEC_PORT, REST_PORT = 11883, 12404, 18080
TEST_CONFIG = ROOT / "tests/e2e_config.yaml"


def write_test_config():
    import yaml
    cfg = yaml.safe_load((ROOT / "config/adapter.yaml").read_text(encoding="utf-8"))
    cfg["signals_file"] = str(ROOT / "config/signals.csv")
    cfg["devices"][0]["port"] = IEC_PORT
    cfg["mqtt"]["port"] = MQTT_PORT
    cfg["api"]["port"] = REST_PORT
    TEST_CONFIG.write_text(yaml.safe_dump(cfg), encoding="utf-8")
procs = {}
messages = {}
results = []


def start(name, args):
    log = open(ROOT / f"tests/{name}.log", "w")
    procs[name] = subprocess.Popen([PY, "-u", *args], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)


def stop(name):
    p = procs.pop(name, None)
    if p:
        p.terminate()
        p.wait(10)


def http(method, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{REST_PORT}{path}", method=method,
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
    results.append(cond)
    print(f"[{'PASS' if cond else 'FAIL'}] {label} {detail}")


try:
    write_test_config()
    start("broker", ["tools/local_broker.py", "--port", str(MQTT_PORT)]); time.sleep(2)
    start("simulator", ["simulator/simulator.py", "--port", str(IEC_PORT), "--api-port", "0"]); time.sleep(1)
    start("adapter", ["-m", "adapter", "--config", str(TEST_CONFIG)])

    sub = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="e2e-test-subscriber")
    sub.on_message = lambda c, u, m: messages.setdefault(m.topic, []).append(m.payload.decode())
    sub.connect("localhost", MQTT_PORT); sub.subscribe("iec104/#"); sub.loop_start()
    time.sleep(14)

    # 1. values arrive on MQTT
    v = messages.get("iec104/substation-A/1/1001", [])
    check("voltage published on MQTT", len(v) >= 3, f"({len(v)} messages)")
    if v:
        ev = json.loads(v[-1]); print("      example:", v[-1])
        check("JSON has name/unit from signal list", ev["name"] == "Line 1 voltage" and ev["unit"] == "kV")
        check("device time converted to UTC correctly", time_ok(ev), f"({ev['deviceTime']} vs received {ev['receivedTime']})")
    gi = [json.loads(m) for m in messages.get("iec104/substation-A/1/2001", [])]
    check("GI snapshot received (reason=interrogation)", any(e["reason"] == "interrogation" for e in gi))
    t = json.loads(messages["iec104/substation-A/1/1003"][-1])
    check("scaled temperature uses scale 0.1", 40 <= t["value"] <= 50, f"(value={t['value']})")
    check("energy counter received", "iec104/substation-A/1/4001" in messages)
    st = json.loads(messages["iec104/substation-A/status"][-1])
    check("status topic says connected", st["connected"] is True, f"({st['state']})")

    # 2. REST
    code, pts = http("GET", "/points?device=substation-A")
    check("REST GET /points", code == 200 and len(pts) >= 6, f"({len(pts)} points)")

    # 3. commands
    code, r = http("POST", "/commands", {"device": "substation-A", "ca": 1, "ioa": 5001, "value": "OFF"})
    check("REST breaker OFF (select+execute) confirmed", code == 200 and r["status"] == "confirmed", f"({r['durationMs']} ms)")
    time.sleep(1)
    b = json.loads(messages["iec104/substation-A/1/2001"][-1])
    check("breaker status changed to OFF", b["value"] == "OFF" and b["reason"] == "command_result_remote", f"({b['value']}, {b['reason']})")

    # command over MQTT: publish to .../cmd, the result arrives on .../cmd/result
    sub.publish("iec104/substation-A/1/5002/cmd", json.dumps({"value": 42.5, "requestId": "e2e-1"}), qos=1)
    time.sleep(2)
    replies = [json.loads(m) for m in messages.get("iec104/substation-A/1/5002/cmd/result", [])]
    r = next((x for x in replies if x.get("requestId") == "e2e-1"), {})
    check("MQTT set-point command confirmed", r.get("status") == "confirmed", json.dumps(r))
    check("power limit updated to 42.5", json.loads(messages["iec104/substation-A/1/1004"][-1])["value"] == 42.5)

    code, r = http("POST", "/commands", {"device": "substation-A", "ca": 1, "ioa": 1001, "value": 1})
    check("command on non-command point rejected", code == 400 and r["status"] == "rejected", r.get("error", ""))
    code, r = http("POST", "/commands", {"device": "substation-A", "ca": 1, "ioa": 5001, "value": "BANANA"})
    check("invalid command value rejected", code == 400, r.get("error", ""))

    # 4. refused command (negative confirmation)
    stop("simulator"); time.sleep(1)
    start("simulator", ["simulator/simulator.py", "--port", str(IEC_PORT), "--api-port", "0", "--refuse-commands"]); time.sleep(8)
    code, r = http("POST", "/commands", {"device": "substation-A", "ca": 1, "ioa": 5001, "value": "ON"})
    check("refused breaker command reported as failed", r["status"] == "failed" and "refused" in r["error"], r.get("error", ""))
    code, r = http("POST", "/commands", {"device": "substation-A", "ca": 1, "ioa": 5002, "value": 99})
    check("refused set-point reported as failed", r["status"] == "failed" and "refused" in r["error"], r.get("error", ""))

    # 5. reconnect + new GI after the device restarted
    n_before = len([m for m in messages.get("iec104/substation-A/1/2001", []) if '"interrogation"' in m])
    check("after device restart: reconnected and GI sent again", n_before >= 2, f"({n_before} GI snapshots of breaker)")

    # 6. adapter health
    code, h = http("GET", "/health")
    check("REST /health", code == 200 and h["devices"]["substation-A"]["connected"], json.dumps(h["devices"]))
    sub.loop_stop()
finally:
    for name in ["adapter", "simulator", "broker"]:
        stop(name)
    TEST_CONFIG.unlink(missing_ok=True)

print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)
