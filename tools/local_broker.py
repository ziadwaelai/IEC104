"""
Tiny MQTT broker for local testing when Mosquitto / Docker is not installed.
Run:  python tools/local_broker.py            (listens on localhost:1883)
      python tools/local_broker.py --port 11883
"""
import argparse
import asyncio

from amqtt.broker import Broker



async def main(port: int) -> None:
    config = {
        "listeners": {"default": {"type": "tcp", "bind": f"localhost:{port}"}},
        "plugins": {"amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}},
    }
    broker = Broker(config)
    await broker.start()
    print(f"MQTT broker listening on localhost:{port}. Ctrl+C to stop.", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        ap = argparse.ArgumentParser()
        ap.add_argument("--port", type=int, default=1883)
        asyncio.run(main(ap.parse_args().port))
    except KeyboardInterrupt:
        pass
