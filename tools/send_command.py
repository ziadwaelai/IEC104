"""
Send a command over MQTT and print the result.
Example:  python tools/send_command.py substation-A 1 5001 OFF
          python tools/send_command.py substation-A 1 5001 OFF --port 11883   (other broker port)
"""
import json
import sys
import threading
import time
import uuid

import paho.mqtt.client as mqtt

args = [a for a in sys.argv[1:] if not a.startswith("--port")]
port = 1883
if "--port" in sys.argv:
    port = int(sys.argv[sys.argv.index("--port") + 1])
    args.remove(str(port))
device, ca, ioa, value = args[0], args[1], args[2], args[3]
try:
    value = json.loads(value)          # numbers / true / false
except json.JSONDecodeError:
    pass                               # plain text like OFF, ON, OPEN, CLOSE

base = f"iec104/{device}/{ca}/{ioa}/cmd"
request_id = uuid.uuid4().hex[:8]
done = []
subscribed = threading.Event()


def on_connect(client, userdata, flags, reason_code, properties):
    client.subscribe(base + "/result", qos=1)   # subscribe only after the broker accepted us


def on_message(client, userdata, msg):
    try:
        done.append(json.loads(msg.payload))
    except ValueError:
        print(f"(ignored non-JSON message on {msg.topic}: {msg.payload[:50]!r})", file=sys.stderr)


c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"send-command-{request_id}")
c.on_connect = on_connect
c.on_subscribe = lambda *args: subscribed.set()
c.on_message = on_message
c.connect("localhost", port)
c.loop_start()
if not subscribed.wait(10):  # be sure we listen for the result before sending the command
    sys.exit("could not subscribe to the MQTT broker")
c.publish(base, json.dumps({"value": value, "requestId": request_id}), qos=1)
for _ in range(150):
    if any(r.get("requestId") == request_id for r in done):
        break
    time.sleep(0.1)
print(json.dumps([r for r in done if r.get("requestId") == request_id] or {"error": "no result (timeout)"}, indent=2))
c.loop_stop()
