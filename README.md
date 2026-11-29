# IEC 104 Adapter

A standalone service that connects to IEC 104 devices (RTUs) and exposes them as a JSON REST API:

```
IEC 104 device  --values-->    [ Adapter service ]  --JSON-->  GET /points
(RTU)           <--commands--  [ Adapter service ]  <--JSON--  POST /commands
```

1. **IEC 104 → JSON:** every value the device sends becomes JSON, available from the API.
2. **JSON → IEC 104:** a JSON request is sent to the device as an IEC 104 command; the response is the device's answer.

Background on the protocol: `IEC104_Quick_Summary.docx` (3 pages).

## Project

```
adapter/        THE SERVICE (deliverable)
  app.py          REST API (FastAPI)
  iec104.py       IEC 104 side (c104 library): receive values, send commands
  codec.py        convert values IEC 104 <-> JSON (value, quality, reason, time)
  events.py       traffic trace: GET /events + console log (docker logs)
  config.py       read adapter.yaml + signals.csv
  Dockerfile
config/
  adapter.yaml          settings (local run)
  adapter.docker.yaml   settings (docker compose)
  signals.csv           name / unit / scale of points, and which command points exist
simulator/      fake substation (IEC 104 server) for tests and the demo  + Dockerfile
thirdparty/     Dockerfile for the independent device (IEC104-RTU-Simulator, window shown in the browser)
demo/           demo screen (one HTML page) for the presentation
tests/          e2e_test.py (our simulator), thirdparty_test.py (independent simulator)
docker-compose.yml   simulator + adapter + demo
```

The c104 library does the protocol work (connection, heartbeat, acknowledgements, reconnect, General Interrogation after each connect). The adapter adds what the library does not do correctly on its own (found during testing, see comments in `iec104.py` / `codec.py`):

- waits for the device's real answer to a command (c104 returns "OK" as soon as a direct command is sent),
- keeps live updates whose type differs from the snapshot type (e.g. `M_DP_NA_1` in GI, `M_DP_TB_1` live),
- applies the device time zone to time stamps (c104 assumes UTC),
- accepts host names for devices (c104 only accepts IP addresses).

Not included on purpose: TLS, redundancy, file transfer.

## Run with Docker

Docker runs inside WSL here, so run the commands in a WSL terminal in the project folder (`cd /mnt/d/IEC104`):

```bash
docker compose up --build -d
```

| Service | URL | What |
|---|---|---|
| adapter | http://localhost:8080/docs | the service: REST API + interactive docs |
| demo | http://localhost:8000 | presentation screen |
| simulator | IEC 104 on port 2404, small API on 8090 | fake substation |

See the real traffic (every IEC 104 frame, JSON value and command):

```bash
docker compose logs -f adapter
```

```
traffic: Client   -> Adapter  JSON command substation-A/1/5001 = OPEN
traffic: Adapter  -> RTU      IEC 104 C_DC_NA_1 switch command SELECT OPEN, IOA 5001, request
traffic: RTU      -> Adapter  IEC 104 C_DC_NA_1 switch command SELECT OPEN, IOA 5001, confirmation positive
traffic: Adapter  -> RTU      IEC 104 C_DC_NA_1 switch command EXECUTE OPEN, IOA 5001, request
traffic: RTU      -> Adapter  IEC 104 C_DC_NA_1 switch command EXECUTE OPEN, IOA 5001, confirmation positive
traffic: RTU      -> Adapter  IEC 104 C_DC_NA_1 switch command, IOA 5001, finished
traffic: Adapter  -> Client   JSON result: CONFIRMED in 2 ms
traffic: RTU      -> Adapter  IEC 104 M_DP_TB_1 switch position, IOA 2001, command_result_remote
traffic: Adapter  -> API      JSON Breaker 1 position = OFF (open)  (good, command_result_remote)
```

Every IEC 104 line also ends with the real frame bytes, e.g. `[68 0E 04 00 1E 00 2E 01 06 00 01 00 89 13 00 81]`.

Stop: `docker compose down`.

Notes:
- **Keep a WSL terminal open** while you use it (e.g. the `logs -f` one). When no WSL terminal is open, WSL shuts down after a short idle time and all containers stop.
- Ports in use? Change them without editing files: `ADAPTER_PORT=18080 DEMO_PORT=18000 IEC_PORT=12404 SIM_API_PORT=18090 docker compose up -d`, then open the demo with `http://localhost:18000/?adapter=http://localhost:18080&sim=http://localhost:18090`.
- Only the adapter (deliverable): `docker build -f adapter/Dockerfile -t iec104-adapter .` and `docker run -p 8080:8080 -v ./config:/app/config iec104-adapter`, with the real device IP in `config/adapter.yaml`.

## Run without Docker (Windows)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

Then 3 terminals in this folder:

```powershell
.venv\Scripts\python simulator\simulator.py
```

```powershell
.venv\Scripts\python -m adapter --config config\adapter.yaml
```

```powershell
.venv\Scripts\python -m http.server 8000 -d demo
```

## Demo

Open http://localhost:8000. The screen has three parts that look deliberately different:

| Part | Looks like | Data comes from |
|---|---|---|
| **Left: Substation A · Bay 1 (RTU)** | a physical device panel: LEDs (power, comms, local, alarm), CB CLOSED / OPEN lamps, digital display, CLOSE / OPEN push-buttons and a REMOTE / LOCAL key switch | the simulator directly (its API on port 8090), **not** the adapter |
| **Middle: Message flow** | **Log** (default): every real message with time, who sends it to whom, the full IEC 104 / JSON text, a plain-English explanation and the **actual bytes on the wire** (hex). **Diagram**: the same messages as a sequence diagram (RTU · Adapter service · Control room). A caption on top explains the current step ("Step 3 of 10 …") | the adapter service (`GET /events`) |
| **Right: Control room** | a grey SCADA operator screen (ISA-101 style: colour only for alarms): single-line diagram (CB-1 filled = closed, hollow = open), measurements with normal ranges, voltage trend, alarm banner, power-limit set-point | **only** the adapter service (REST API) |

Because the device panel and the control room get their data from different places, when both show the same state it proves the data really went through IEC 104 and the adapter. Keep `docker compose logs -f adapter` open next to it: the same steps appear in the real service logs.

Scenarios to show:

1. **Control room → substation:** click **Operate CB-1…** (or the breaker symbol), choose OPEN, then **Execute**, like a real SCADA operator. The flow shows: JSON command → IEC 104 SELECT → ✓ → EXECUTE → ✓ → finished → JSON result → device reports its new position → JSON → control room updates. Current drops to 0 A.
2. **Substation → control room:** press **O / OPEN** or **I / CLOSE** on the device panel (a technician on site). The device sends an IEC 104 event → adapter → JSON → the control room updates by itself.
3. **Refused command:** turn the key to **LOCAL** (amber LED), then operate CB-1 from the control room. The device refuses (red arrow, red result); the breaker does not move.

**Playback** (top of the message flow): *2 s* (default) or *1 s* per step, *Manual* (press **Next ▶** for each step), or *Live*. During playback both panels wait and change at the right step. Tick **measurements** to also show the voltage/current traffic.

## Demo with the independent simulator

The same demo screen can run against [IEC104-RTU-Simulator](https://github.com/med7at69/IEC104-RTU-Simulator), a device that is **not** built on our code or library. This shows the adapter works with a real third-party IEC 104 implementation.

### With Docker (recommended)

```bash
docker compose --profile thirdparty up --build -d
docker compose logs -f adapter-thirdparty
```

| What | URL |
|---|---|
| demo screen | http://localhost:8000/?profile=thirdparty&adapter=http://localhost:8081 |
| the device's own window (in the browser) | http://localhost:6080/vnc.html?autoconnect=1&resize=scale (also the **Open device window** button on the demo screen) |
| its adapter API | http://localhost:8081/docs |

The device container downloads the simulator (fixed version) at build time and starts it **already configured** from `config/thirdparty/` (station 5, port 2405, its points and the on-demand events). You don't need its settings screen; its window is only for watching its log and sending events.

| Direction | How |
|---|---|
| Control room → device | Operate CB-1 on the demo screen (command IOA 7001). The device window logs the command; the breaker changes on both sides. |
| Device → control room | In the device window, type index **10** (breaker open), **11** (closed), **12** / **13** (alarm on / off) in *Index to send*, leave *Duration* empty, press **Send**. The value arrives through the adapter as a live event. |

Notes: this device starts with its alarm point ON (red banner); send index 13 to clear it. If *Duration in sec* has a number, the device repeats the event for that many seconds. It does not support set-points or local mode. If you restart only the device container, restart `adapter-thirdparty` too.

### Without Docker (Windows)

1. The device, from its run folder (see "Testing against an independent simulator" for the one-time setup): `..\.venv\Scripts\python ..\IEC104-RTU-Simulator\iec104rs.py -i iec104rs.csv`
2. The adapter, from this folder: `.venv\Scripts\python -m adapter --config config\thirdparty\adapter.yaml`
3. The page: `.venv\Scripts\python -m http.server 8000 -d demo`, then open http://localhost:8000/?profile=thirdparty&adapter=http://localhost:8081

It accepts one connection at a time: after stopping the adapter, wait a few seconds before starting it again.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | connection status per device |
| GET | `/points?device=...` | latest value of all points |
| GET | `/points/{device}/{ca}/{ioa}` | latest value of one point |
| GET | `/events?after={id}` | traffic trace (IEC 104 frames, JSON, commands) |
| POST | `/devices/{device}/interrogation` | ask the device for all values again |
| POST | `/commands` | send a command |

### IEC 104 → JSON (`GET /points/substation-A/1/1001`)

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
| `value` | `true/false` (on/off), `"ON"/"OFF"/"INTERMEDIATE"/"INDETERMINATE"` (breakers: ON = closed), number (x `scale` from signals.csv) |
| `quality` | `good`, or the main problem: `invalid`, `stale`, `overflow`, `blocked` |
| `reason` | `spontaneous` (changed), `interrogation` (snapshot), `periodic`, `command_result_remote` / `_local` ... |
| `deviceTime` | device time stamp in UTC, `null` if the type has none |

### JSON → IEC 104 (`POST /commands`)

Only points in `signals.csv` with a `C_...` type and `writable=true` accept commands.

```json
{"device": "substation-A", "ca": 1, "ioa": 5001, "value": "OPEN", "requestId": "optional-id"}
```

Response:

```json
{"device": "substation-A", "ca": 1, "ioa": 5001, "name": "Breaker 1 command", "value": "OPEN",
 "status": "confirmed", "error": null, "durationMs": 2, "requestId": "optional-id"}
```

| `status` | HTTP | Meaning |
|---|---|---|
| `confirmed` | 200 | device accepted the command |
| `rejected` | 400 | not sent: unknown/not writable point, bad value, device offline |
| `failed` | 502 | device refused it, or did not answer within `command_timeout_s` |

Values: single/double command `ON`/`OFF` (also `true`/`false`, `CLOSE`/`OPEN`); step `HIGHER`/`LOWER`; set-point a number. Breakers (double commands) use select-before-operate automatically.

## Configuration

`config/adapter.yaml`:

```yaml
log_traffic: true              # trace every frame / JSON / command in the console (docker logs)
command_timeout_s: 10
devices:
  - name: substation-A         # your name, used in the JSON
    host: 127.0.0.1            # device IP or host name
    port: 2404
    common_addresses: [1]
    timezone: UTC              # device clock: UTC | local | Africa/Cairo ...
api:
  port: 8080
  cors_origins: ["*"]          # browser apps allowed to call the API; restrict in production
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
| 2001 | double point | Breaker 1 position (set by command 5001 or locally) |
| 3001 | single point | Fire alarm (rare spontaneous event) |
| 4001 | counter | Energy meter (periodic every 10 s) |
| 5001 | double command | Breaker 1 open/close (select-before-operate) |
| 5002 | set-point float | Power limit |

Options: `--port`, `--ca`, `--api-port` (8090, 0 = off), `--api-host` (0.0.0.0 in Docker), `--bad-quality` (voltage sometimes INVALID), `--refuse-commands`.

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

Starts the simulator and the adapter **on separate test ports** (12404 / 18080, so it can run next to your normal setup) and checks, through the REST API only: values and JSON format, time stamps, the traffic trace, commands (confirmed, refused, invalid), and reconnect after the device restarts. Expected: `19/19 checks passed`.

## Notes

- **Libraries:** [c104](https://github.com/Fraunhofer-FIT-DIEN/iec104-python) (GPLv3), FastAPI, PyYAML. GPLv3 is fine for an internal PoC; check licensing before shipping a product.
- **Security:** IEC 104 has no encryption or passwords. Run it on a private network only, and restrict `cors_origins`.
