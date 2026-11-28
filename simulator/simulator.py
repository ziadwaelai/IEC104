"""
Fake IEC 104 device (RTU) for testing the adapter.

It plays the SERVER side: it listens on TCP port 2404 and behaves like a small
substation with one station (CA = 1):

  IOA  Type        Meaning                     Behaviour
  1001 M_ME_TF_1   Line 1 voltage (kV)         changes every 2 s
  1002 M_ME_TF_1   Line 1 current (A)          changes every 2 s
  1003 M_ME_TE_1   Transformer temp (x0.1 C)   changes every 5 s
  2001 M_DP_TB_1   Breaker 1 position          changed by command 5001
  3001 M_SP_TB_1   Fire alarm                  toggles now and then
  4001 M_IT_NA_1   Energy counter (kWh)        sent every 10 s (periodic)
  5001 C_DC_NA_1   Breaker 1 command           select-before-operate, updates 2001
  5002 C_SE_NC_1   Power limit set-point (MW)  direct, updates 1004
  1004 M_ME_NC_1   Power limit (MW)            current set-point value

Options:
  --port 2404        TCP port
  --ca 1             common address of the station
  --bad-quality      now and then send the voltage with the INVALID quality flag
  --refuse-commands  refuse every command (to test negative confirmations)

Run:  python simulator/simulator.py
Stop: Ctrl+C
"""
import argparse
import random
import sys
import time

import c104


def build_server(port: int, ca: int, refuse_commands: bool) -> tuple[c104.Server, dict]:
    server = c104.Server(ip="0.0.0.0", port=port)
    station = server.add_station(common_address=ca)

    p = {}
    # --- monitoring points (device -> adapter) ---
    p["voltage"] = station.add_point(io_address=1001, type=c104.Type.M_ME_TF_1)
    p["current"] = station.add_point(io_address=1002, type=c104.Type.M_ME_TF_1)
    p["temperature"] = station.add_point(io_address=1003, type=c104.Type.M_ME_TE_1)
    p["power_limit"] = station.add_point(io_address=1004, type=c104.Type.M_ME_NC_1)
    p["breaker"] = station.add_point(io_address=2001, type=c104.Type.M_DP_TB_1)
    p["alarm"] = station.add_point(io_address=3001, type=c104.Type.M_SP_TB_1)
    # report_ms = periodic transmission (COT = periodic) handled by the library
    p["energy"] = station.add_point(io_address=4001, type=c104.Type.M_IT_NA_1, report_ms=10_000)

    # initial values
    p["voltage"].value = 132.0
    p["current"].value = 400.0
    p["temperature"].value = c104.Int16(450)  # 45.0 C (scale 0.1)
    p["power_limit"].value = 50.0
    p["breaker"].value = c104.Double.ON  # ON = closed
    p["alarm"].value = False
    p["energy"].value = 100_000

    # --- command points (adapter -> device) ---
    breaker_cmd = station.add_point(
        io_address=5001,
        type=c104.Type.C_DC_NA_1,
        related_io_address=2001,
        related_io_autoreturn=True,  # send 2001 back with COT "return info remote"
        command_mode=c104.CommandMode.SELECT_AND_EXECUTE,
    )
    limit_cmd = station.add_point(
        io_address=5002,
        type=c104.Type.C_SE_NC_1,
        related_io_address=1004,
        related_io_autoreturn=True,
    )

    def on_breaker_cmd(point: c104.Point, previous_info: c104.Information, message: c104.IncomingMessage) -> c104.ResponseState:
        if refuse_commands:
            print(f"[sim] breaker command REFUSED (select={message.is_select_command})")
            return c104.ResponseState.FAILURE
        if message.is_select_command:
            print("[sim] breaker SELECTED")
            return c104.ResponseState.SUCCESS
        new_state = point.value  # c104.Double.ON / OFF
        print(f"[sim] breaker EXECUTE -> {new_state}")
        p["breaker"].value = new_state
        return c104.ResponseState.SUCCESS

    def on_limit_cmd(point: c104.Point, previous_info: c104.Information, message: c104.IncomingMessage) -> c104.ResponseState:
        if refuse_commands:
            print("[sim] set-point REFUSED")
            return c104.ResponseState.FAILURE
        print(f"[sim] power limit set-point -> {point.value}")
        p["power_limit"].value = float(point.value)
        return c104.ResponseState.SUCCESS

    breaker_cmd.on_receive(callable=on_breaker_cmd)
    limit_cmd.on_receive(callable=on_limit_cmd)

    def on_connect(server: c104.Server, ip: str) -> bool:
        print(f"[sim] client connected from {ip}")
        return True  # accept every client

    server.on_connect(callable=on_connect)
    return server, p


def main() -> None:
    ap = argparse.ArgumentParser(description="Fake IEC 104 RTU for testing")
    ap.add_argument("--port", type=int, default=2404)
    ap.add_argument("--ca", type=int, default=1)
    ap.add_argument("--bad-quality", action="store_true")
    ap.add_argument("--refuse-commands", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # show logs immediately

    server, p = build_server(args.port, args.ca, args.refuse_commands)
    server.start()
    print(f"[sim] IEC 104 simulator listening on 0.0.0.0:{args.port}, CA={args.ca}. Ctrl+C to stop.")

    tick = 0
    try:
        while True:
            time.sleep(1)
            tick += 1
            if not server.has_active_connections:
                continue

            if tick % 2 == 0:
                v = round(132.0 + random.uniform(-2.5, 2.5), 2)
                quality = c104.Quality()
                if args.bad_quality and random.random() < 0.2:
                    quality = c104.Quality.Invalid
                p["voltage"].info = c104.ShortInfo(actual=v, quality=quality)
                p["voltage"].transmit(cause=c104.Cot.SPONTANEOUS)

                p["current"].value = round(400.0 + random.uniform(-30, 30), 1)
                p["current"].transmit(cause=c104.Cot.SPONTANEOUS)

            if tick % 5 == 0:
                p["temperature"].value = c104.Int16(450 + random.randint(-20, 20))
                p["temperature"].transmit(cause=c104.Cot.SPONTANEOUS)

            if tick % 10 == 0:
                p["energy"].value = p["energy"].value + random.randint(5, 20)

            if random.random() < 0.05:
                p["alarm"].value = not p["alarm"].value
                p["alarm"].transmit(cause=c104.Cot.SPONTANEOUS)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
        print("[sim] stopped")


if __name__ == "__main__":
    main()
