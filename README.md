# IEC 104 Adapter (PoC)

Reads data from **IEC 104** devices (RTUs) and publishes it as **JSON** over **MQTT** and a small **REST API**.
It can also send **commands** from JSON to the device (open/close a breaker, change a set-point).

```
[ IEC 104 device ] --IEC 104 (TCP 2404)--> [ Adapter ] --JSON--> MQTT broker / REST API
  (or the simulator)                          client                      |
                     <------- commands ------           <--- JSON commands
```

Background on the protocol: see `IEC104_Quick_Summary.docx` (3 pages).

## What it covers

| Area | Supported |
|---|---|
| Connection | Connect, STARTDT, heartbeat, auto-reconnect (handled by the c104 library) |
| After every connect | General Interrogation (all values), clock sync, counter interrogation |
| Values | All common monitoring types: on/off, double point (breakers), float, scaled, normalized, step, counters, with or without time stamp |
| JSON | Value, quality flags, reason (COT), device time converted to UTC, name/unit/scale from a signal list |
| Outputs | MQTT (retained last value per point), REST API, console |
| Commands | Single, double (select-before-operate), regulating step, set-points. The adapter waits for the device confirmation and reports confirmed / refused / timeout |
| Safety | Commands only on points marked `writable` in the signal list. One command at a time per point |

**Not covered on purpose (keep it simple):** TLS/security, redundant connections, file transfer, parameter loading, Kafka.

## Project layout

```
adapter/            the adapter
  main.py             starts everything, routes data and commands
  iec104_client.py    IEC 104 side (c104 library): connections, values, commands
  mapping.py          IEC 104 values -> JSON values (quality, time, reason)
  outputs.py          MQTT + console output
  rest_api.py         REST API
  config.py           reads adapter.yaml + signals.csv
simulator/
  simulator.py        fake IEC 104 device (RTU) for testing
config/
  adapter.yaml        adapter settings (devices, MQTT, REST)
  signals.csv         signal list: name/unit/scale of each point, command points
  adapter.docker.yaml + mosquitto.conf   used by docker-compose
  thirdparty/         config for testing with the independent simulator
tools/
  local_broker.py     small MQTT broker in Python (if you have no Mosquitto/Docker)
  send_command.py     send a command over MQTT and print the result
tests/
  e2e_test.py         end-to-end test with our simulator (18 checks)
  thirdparty_test.py  test against the independent IEC104-RTU-Simulator (19 checks)
```

## Quick start (Windows, no Docker)

One-time setup:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
```

Then open **3 terminals** in this folder:

```powershell
.venv\Scripts\python tools\local_broker.py
```

```powershell
.venv\Scripts\python simulator\simulator.py
```

```powershell
.venv\Scripts\python -m adapter --config config\adapter.yaml
```

You now have live data. To see it:

- **MQTT:** connect [MQTT Explorer](https://mqtt-explorer.com/) to `localhost:1883` and open the `iec104` topic.
- **REST:** open http://localhost:8080/api/points in a browser.

If you have Mosquitto installed already, skip `local_broker.py`.

## Quick start (Docker)

```powershell
docker compose up --build
```

Starts Mosquitto, the simulator and the adapter. Same ports as above (1883 MQTT, 8080 REST, 2404 IEC 104).

## The JSON

Topic `iec104/{device}/{ca}/{ioa}`, e.g. `iec104/substation-A/1/1001`:

```json
{
  "device": "substation-A", "ca": 1, "ioa": 1001,
  "name": "Line 1 voltage", "unit": "kV",
  "type": "M_ME_TF_1", "typeId": 36,
  "value": 131.48,
  "quality": "good", "qualityFlags": [],
  "reason": "spontaneous", "cot": 3, "test": false,
  "deviceTime": "2026-11-28T20:22:04.711Z",
  "receivedTime": "2026-11-28T20:22:04.741Z"
}
```

| Field | Meaning |
|---|---|
| `value` | `true/false` (on/off), `"ON"/"OFF"/"INTERMEDIATE"/"INDETERMINATE"` (breakers), numbers (measurements x `scale`), integer (counters) |
| `quality` | `good`, or the most important problem: `invalid`, `stale`, `overflow`, `blocked` |
| `reason` | `spontaneous` (changed), `interrogation` (snapshot), `periodic`, `command_result_remote` (changed by our command) ... |
| `deviceTime` | time stamp from the device, in UTC (`null` if the type has no time stamp) |

Other topics:

| Topic | Content |
|---|---|
| `iec104/{device}/status` | `{"state": "OPEN", "connected": true, ...}` (retained) |
| `iec104/adapter/status` | `online` / `offline` (last will) |
| `iec104/{device}/{ca}/{ioa}/cmd` | send a command here |
| `iec104/{device}/{ca}/{ioa}/cmd/result` | command result |

## Sending commands

Command points must be in `config/signals.csv` with a `C_...` type and `writable=true`.

**MQTT:** publish to `iec104/substation-A/1/5001/cmd`:

```json
{"value": "OFF", "requestId": "my-id-1"}
```

or use the helper:

```powershell
.venv\Scripts\python tools\send_command.py substation-A 1 5001 OFF
```

**REST:**

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8080/api/commands -ContentType application/json -Body '{"device":"substation-A","ca":1,"ioa":5001,"value":"OFF"}'
```

Result:

```json
{"device": "substation-A", "ca": 1, "ioa": 5001, "type": "C_DC_NA_1", "value": "OFF",
 "mode": "SELECT_AND_EXECUTE", "status": "confirmed", "error": null, "durationMs": 16}
```

`status` is `confirmed`, `failed` (device refused or did not answer within `command_timeout_s`) or `rejected` (adapter refused: unknown point, not writable, bad value, device offline).

Accepted values: single command `true/false` or `ON/OFF`; double command `ON/OFF` (also `CLOSE/OPEN`); step `HIGHER/LOWER`; set-points a number.

## REST API

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | connection status of each device |
| GET | `/api/points?device=substation-A` | latest value of all points |
| GET | `/api/points/{device}/{ca}/{ioa}` | latest value of one point |
| POST | `/api/devices/{device}/interrogation` | ask the device for all values again |
| POST | `/api/commands` | send a command (see above) |

## Configuration

`config/adapter.yaml`: one entry per device:

```yaml
devices:
  - name: substation-A        # your name, used in topics and JSON
    host: 127.0.0.1           # device IP
    port: 2404
    common_addresses: [1]
    timezone: UTC             # time zone of the device clock: UTC | local | Africa/Cairo ...
    counter_interrogation: true
    gi_interval_s: 0          # repeat General Interrogation every N s (0 = only after connect)
```

**`timezone` matters.** IEC 104 time stamps carry no time zone: some devices send UTC, others local time. Set it per device, otherwise `deviceTime` is off by hours. Our simulator sends UTC; the IEC104-RTU-Simulator sends the PC's local time.

`config/signals.csv`: the signal list. Monitoring points are discovered automatically, so the list is only needed to add `name`, `unit`, `scale`, and to declare command points:

```csv
device,ca,ioa,type,name,unit,scale,writable
substation-A,1,1003,M_ME_TE_1,Transformer temperature,C,0.1,
substation-A,1,5001,C_DC_NA_1,Breaker 1 command,,1,true
```

## The simulator

`simulator/simulator.py` is a fake substation (CA 1) with changing values:

| IOA | Type | Point |
|---|---|---|
| 1001 / 1002 | float | Line 1 voltage / current (change every 2 s) |
| 1003 | scaled | Transformer temperature (x 0.1 C, every 5 s) |
| 1004 | float | Power limit (set by command 5002) |
| 2001 | double point | Breaker 1 position (set by command 5001) |
| 3001 | single point | Fire alarm (toggles now and then) |
| 4001 | counter | Energy meter (periodic every 10 s) |
| 5001 | double command | Breaker 1 open/close (select-before-operate) |
| 5002 | set-point float | Power limit |

Test options:

- `--bad-quality`: sometimes sends the voltage as INVALID
- `--refuse-commands`: refuses every command
- `--port`, `--ca`: change port / common address

## Testing against an independent simulator

Our simulator uses the same library (c104) as the adapter, so a library mistake could hide on both sides. The adapter was also tested against [IEC104-RTU-Simulator](https://github.com/med7at69/IEC104-RTU-Simulator) (free, GPL-3.0, written from scratch, not using c104). Result: **19/19 checks passed**.

Setup used (files in `config/thirdparty/`):

1. Download it (e.g. `git clone https://github.com/med7at69/IEC104-RTU-Simulator.git`) into its **own folder outside this project**, with its own venv:

   ```powershell
   py -3.12 -m venv .venv
   .venv\Scripts\pip install pywin32
   ```

2. Make a run folder next to it with `iec104rs.csv` (copy of `config/thirdparty/iec104rs.csv`) and `data\test.csv` (copy of `config/thirdparty/iodata-test.csv`). It simulates one RTU: CA 5, port 2405, 10 monitoring points, a breaker (double command 7001 → status 2001) and a pump (single command 7002 → status 3001).
   Our `iec104rs.csv` has **no `ntp_server` lines on purpose**: with them the program tries to change the PC clock.

3. Start it from the run folder (a small window opens):

   ```powershell
   ..\.venv\Scripts\python ..\IEC104-RTU-Simulator\iec104rs.py -i iec104rs.csv
   ```

4. Run the test (it starts the adapter with `config/thirdparty/adapter.yaml`, REST on port 8081):

   ```powershell
   .venv\Scripts\python tests\thirdparty_test.py
   ```

What this test found and what was fixed in the adapter:

| Finding | Fix |
|---|---|
| The device answers the GI **without** time stamps (e.g. `M_DP_NA_1`) but sends live changes **with** time stamps (`M_DP_TB_1`) for the same point. This is common in real devices. c104 binds a point to one type and silently dropped the live changes | The adapter now also handles c104's "mismatched type" messages, so no value is lost. The JSON `type` shows the type actually received |
| This device sends **local** time stamps; c104 always assumes UTC | Per-device `timezone` setting, applied correctly (see Configuration) |
| No set-points, counters or negative confirmations in this simulator | Those are covered by our own simulator tests |

## Automated test

```powershell
.venv\Scripts\python tests\e2e_test.py
```

Starts the broker, simulator and adapter **on separate test ports** (11883 / 12404 / 18080, so it can run while your normal stack is running), then checks values, JSON format, time stamps, REST, commands (confirmed, refused, invalid), and reconnect after the device restarts. Expected: `18/18 checks passed`.

## Notes

- **Libraries:** [c104](https://github.com/Fraunhofer-FIT-DIEN/iec104-python) (GPLv3), paho-mqtt, PyYAML. GPLv3 is fine for an internal PoC; check licensing before shipping a product.
- **Security:** IEC 104 has no encryption or passwords. Run it on a private network only.
- **Ports:** if 2404, 1883 or 8080 are in use, change them in `config/adapter.yaml` and the simulator `--port` option.
