# IEC 104 Adapter (PoC)

The adapter does two things:

```
IEC 104 device  --values-->    [ Adapter ]  --JSON-->      MQTT  +  REST API (FastAPI)
(RTU / simulator) <--commands-- [ Adapter ]  <--JSON--      MQTT  or POST /commands
```

1. **IEC 104 → JSON:** every value the device sends becomes one JSON message.
2. **JSON → IEC 104:** a JSON command is sent to the device; the device answer comes back as JSON.

Background on the protocol: `IEC104_Quick_Summary.docx` (3 pages).

## Code

```
adapter/
  app.py        wires everything together + REST API (FastAPI)
  iec104.py     IEC 104 side (c104 library): receive values, send commands
  codec.py      convert values IEC 104 <-> JSON (value, quality, reason, time)
  mqtt.py       MQTT publish / subscribe
  config.py     read adapter.yaml + signals.csv
  events.py     event log for the demo screen (GET /events)
  static/index.html   the demo screen (GET /)
simulator/
  simulator.py  fake substation (IEC 104 server) + small API for the demo screen
config/
  adapter.yaml  settings: devices, MQTT, API
  signals.csv   name / unit / scale of points, and which command points exist
tools/          local MQTT broker (for testing without Mosquitto)
tests/          e2e_test.py (our simulator), thirdparty_test.py (independent simulator)
```

The c104 library does the protocol work (connection, heartbeat, acknowledgements, reconnect, General Interrogation after each connect). The adapter adds three things the library does not do correctly on its own (found during testing, see comments in `iec104.py` / `codec.py`):

- waits for the device's real answer to a command (c104 returns "OK" as soon as a direct command is sent),
- keeps live updates whose type differs from the snapshot type (e.g. `M_DP_NA_1` in GI, `M_DP_TB_1` live),
- applies the device time zone to time stamps (c104 assumes UTC).

Not included on purpose: TLS, redundancy, file transfer, Kafka.

## Run it (Windows)

One-time setup:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

Then 3 terminals in this folder:

```powershell
.venv\Scripts\python tools\local_broker.py
```

```powershell
.venv\Scripts\python simulator\simulator.py
```

```powershell
.venv\Scripts\python -m adapter --config config\adapter.yaml
```

- **Demo screen:** http://localhost:8080 (see "Demo" below)
- **API docs (try it in the browser):** http://localhost:8080/docs
- **Latest values:** http://localhost:8080/points
- **MQTT:** connect [MQTT Explorer](https://mqtt-explorer.com/) to `localhost:1883`, topic `iec104/#`

Skip `local_broker.py` if you have Mosquitto.

## Demo

Open http://localhost:8080. The screen has three parts:

| Part | Shows | Data comes from |
|---|---|---|
| **Left: Substation (RTU)** | the real breaker on site, its measurements, "local" buttons | the simulator directly (its API on port 8090), **not** the adapter |
| **Right: Control room** | the same breaker and measurements, Open/Close buttons, power-limit set-point | **only** the adapter (JSON from the REST API) |
| **Bottom: Live message flow** | every step: JSON command, IEC 104 frames (select, execute, confirmations), JSON published | the adapter (`GET /events`) |

Because the two sides get their data from different places, when both show the same state it proves the data really went through IEC 104 and the adapter.

Scenarios to show:

1. **Control room → substation:** click **Open** on the right. The log shows: JSON command → IEC 104 SELECT → confirmation → EXECUTE → confirmation → new breaker position from the device → JSON → the screen updates. Both breakers turn green (open); current drops to 0 A.
2. **Substation → control room:** click **Close locally** on the left (a technician on site). The device sends an IEC 104 event (`command_result_local`) → adapter → JSON → the right side updates by itself.
3. **Refused command:** tick **Local mode** on the left, then click **Close** on the right. The device refuses (negative confirmation, shown in red); the breaker does not move.

Tick **Show measurement updates** to also see the voltage/current traffic every 2 seconds.

## IEC 104 → JSON

MQTT topic `iec104/{device}/{ca}/{ioa}` (retained), and `GET /points`:

```json
{
  "device": "substation-A", "ca": 1, "ioa": 1001,
  "name": "Line 1 voltage", "unit": "kV",
  "type": "M_ME_TF_1",
  "value": 131.48,
  "quality": "good", "qualityFlags": [],
  "reason": "spontaneous",
  "test": false,
  "deviceTime": "2026-11-28T20:22:04.711Z",
  "receivedTime": "2026-11-28T20:22:04.741Z"
}
```

| Field | Meaning |
|---|---|
| `value` | `true/false` (on/off), `"ON"/"OFF"/"INTERMEDIATE"/"INDETERMINATE"` (breakers), number (x `scale` from signals.csv) |
| `quality` | `good`, or the main problem: `invalid`, `stale`, `overflow`, `blocked` |
| `reason` | `spontaneous` (changed), `interrogation` (snapshot), `periodic`, `command_result_remote` ... |
| `deviceTime` | device time stamp in UTC, `null` if the type has none |

Device connection status: topic `iec104/{device}/status` and `GET /health`.

## JSON → IEC 104 (commands)

Only points in `signals.csv` with a `C_...` type and `writable=true` accept commands.

**REST** (or use http://localhost:8080/docs):

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8080/commands -ContentType application/json -Body '{"device":"substation-A","ca":1,"ioa":5001,"value":"OFF"}'
```

**MQTT:** publish `{"value": "OFF", "requestId": "abc"}` to `iec104/substation-A/1/5001/cmd`; the result comes on `.../cmd/result` (e.g. with MQTT Explorer).

Result:

```json
{"device": "substation-A", "ca": 1, "ioa": 5001, "value": "OFF",
 "status": "confirmed", "error": null, "durationMs": 14, "requestId": null}
```

| `status` | Meaning |
|---|---|
| `confirmed` | device accepted the command |
| `failed` | device refused it, or did not answer within `command_timeout_s` |
| `rejected` | not sent: unknown/not writable point, bad value, device offline |

Values: single/double command `ON`/`OFF` (also `true`/`false`, `CLOSE`/`OPEN`); step `HIGHER`/`LOWER`; set-point a number. Breakers (double commands) use select-before-operate automatically.

## REST API

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | connection status per device |
| GET | `/points?device=...` | latest value of all points |
| GET | `/points/{device}/{ca}/{ioa}` | latest value of one point |
| POST | `/devices/{device}/interrogation` | ask the device for all values again |
| POST | `/commands` | send a command |

## Configuration

`config/adapter.yaml`:

```yaml
devices:
  - name: substation-A        # your name, used in topics and JSON
    host: 127.0.0.1
    port: 2404
    common_addresses: [1]
    timezone: UTC             # device clock: UTC | local | Africa/Cairo ...
```

**`timezone` matters:** IEC 104 time stamps have no time zone. Some devices send UTC, others local time. If it is wrong, `deviceTime` is off by hours.

`config/signals.csv`: points are discovered automatically; this file only adds name/unit/scale and declares command points:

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
- `--api-port`: port of the small API used by the demo screen (default 8090, 0 = off)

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

- **Libraries:** [c104](https://github.com/Fraunhofer-FIT-DIEN/iec104-python) (GPLv3), paho-mqtt, FastAPI, PyYAML. GPLv3 is fine for an internal PoC; check licensing before shipping a product.
- **Security:** IEC 104 has no encryption or passwords. Run it on a private network only.
- **Ports:** if 2404, 1883, 8080 or 8090 are in use, change them in `config/adapter.yaml` and the simulator `--port` option.
